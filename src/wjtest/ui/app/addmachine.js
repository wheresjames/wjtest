// wjtest's web UI: Add a machine: from a blueprint, a custom image or an ISO. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, gb, onNode, pageHead } from "./screentools.js";
import { hubBack } from "./machines.js";
import { copyText, dlProgress } from "./errors.js";
import { appearanceFields, appearanceValues, dialog, field, HW_PARTS } from "./workbench.js";
import { sizeTxt, waitJob } from "./disks.js";
import { bpLink, cmMode } from "./blueprints.js";
import { acAliasNote, acEnvCard, acEnvName, acEnvSave } from "./addimage.js";
import { newToolPicker, wireToolPicker } from "./toolpicker.js";

// Add a machine: everything it is made from, from its blueprint:
// the source, how wjtest gets in, the base's packages and hooks, the desktop; any of it
// changed here becomes the user's own blueprint, a layer on the one chosen (saved before the
// machine is added from it).
export const addState = { list: [], bp: null, name: "", desktop: "", layer: null, files: {}, named: false, filter: "" };
// The Environment and Alias steps' state, as acState has them.
const addEs = { envs: [], names: {}, list: [], bp: "", env: "", envName: "", named: false, alias: "", ps: newToolPicker(() => addAgain()) };
// The page again, with what's typed kept.
function addAgain() {
  addTyped();
  addRender();
}
function addTyped() {
  const a = document.getElementById("f-alias"), e = document.getElementById("ac-envname");
  if (a) addEs.alias = a.value;
  if (e) { addEs.envName = e.value.trim(); addEs.named = addEs.named && !!addEs.envName; }
  if (addState.start === "image") customRead();
}
const deepMerge = (a, b) => {
  const out = { ...(a || {}) };
  for (const [k, v] of Object.entries(b || {})) out[k] = v && typeof v === "object" && !Array.isArray(v) && typeof out[k] === "object" && !Array.isArray(out[k]) ? deepMerge(out[k], v) : v;
  return out;
};
const layerSet = (path, value) => {   // addState.layer[path...] = value
  const L = addState.layer;
  let o = L;
  path.slice(0, -1).forEach((k) => { o[k] = o[k] && typeof o[k] === "object" ? o[k] : {}; o = o[k]; });
  o[path[path.length - 1]] = value;
};
const layerHas = (path) => path.reduce((o, k) => (o && typeof o === "object" && k in o ? o[k] : undefined), addState.layer) !== undefined;
const addChanged = () => Object.keys(addState.layer).some((k) => k !== "blueprint") || Object.keys(addState.files).length > 0;

export async function viewAdd() {
  // Machines' blueprints: cloud images, and ISOs or disk images installed by hand or taken as they are.
  // Windows and macOS (unattended installs) too; macOS only where Apple Virt can run (a Mac).
  const [all, engines, envl, catalog, al] = await Promise.all([api("/blueprints"), api("/engines").catch(() => []),
    state.where ? [] : api("/envs").catch(() => []), api("/toolsets").catch(() => []), api("/aliases").catch(() => ({}))]);
  Object.assign(addEs, { envs: envl, names: { ...(al.aliases || {}), ...(al.layers || {}) }, list: all.filter((b) => b.kind === "container"), env: "", envName: "", named: false, alias: "",
    ps: newToolPicker(() => addAgain()) });
  addEs.ps.catalog = catalog;
  const mac = (engines || []).some((e) => e.id === "applevirt" && e.state !== "unsupported");
  addState.list = all.filter((b) => !b.has_errors && !b.abstract && (["cloud-image", "bootstrap", "plain"].includes(b.kind)
    || (b.kind === "unattended" && (b.system?.os !== "macos" || mac))));
  addState.info = await api("/info").catch(() => ({}));       // its CPU: which arches run natively there
  const pick = addState.list.find((b) => b.name === addState.name) ? addState.name : (addState.list.find((b) => b.name === "debian-13") || addState.list[0])?.name;
  Object.assign(addState, { start: "blueprint", custom: null, named: false, filter: "", hardware: null, hwBase: null, hwParts: null, dlFiles: null, baseOpen: undefined, look: null });
  await addLoad(pick);
  state.refresh = () => {};                // a form: not redrawn by the node's events
}

async function addLoad(name, desktop) {
  const bp = await api(`/blueprints/${encodeURIComponent(name)}`);
  const desks = Object.keys(bp.manifest.desktops || {});
  // Only Linux has a console choice: Windows and macOS bring their own desktop.
  const linux = (bp.manifest.system?.os || "linux") === "linux";
  addState.desktop = desktop && (desks.includes(desktop) || (linux && desktop === "console")) ? desktop : desks[0] || (linux ? "console" : "");
  addState.bp = addState.desktop ? await api(`/blueprints/${encodeURIComponent(name)}?desktop=${encodeURIComponent(addState.desktop)}`) : bp;
  addState.name = name;
  addState.layer = { blueprint: { extends: name } };
  addState.files = {};
  addRender();
}

function addRender() {
  const st = addState, bp = st.bp;
  if (st.start === "image") { customRender(); return; }
  if (bp.kind === "bootstrap" || bp.kind === "plain") { byHandRender(); return; }
  const m = deepMerge(bp.manifest, st.layer);
  const src = m.source || {}, sys = m.system || {}, dsk = (m.desktops || {})[st.desktop] || {};
  const pv = bp.preview || {};
  const chg = (...paths) => (paths.some((p) => layerHas(p)) ? ` ${badge("changed", "warn")}` : "");
  const edit = (path, label) => `<button class="linkish addedit" data-aedit="${esc(path.join("."))}" title="change ${esc(label)}" aria-label="change ${esc(label)}">✎</button>`;
  const chips = (v, none = "none") => (Array.isArray(v) && v.length ? `<span class="chiplist">${v.map((x) => `<span class="pkchip">${esc(x)}</span>`).join("")}</span>` : `<span class="muted">${none}</span>`);
  const row = (label, value, cls = "") => `<div class="arow${cls ? ` ${cls}` : ""}"><div class="alabel">${label}</div><div class="avalue">${value}</div></div>`;
  const hasFile = (rel) => (rel in st.files ? st.files[rel] !== null : bp.files.includes(rel));
  const fileRow = (rel, label, hint) => {
    const have = hasFile(rel);
    const owner = rel in st.files ? "changed here" : bp.file_owner?.[rel];
    return row(label, `${have ? `<code>${esc(rel)}</code> <span class="muted">${esc(owner || "")}</span>` : `<span class="muted">${hint}</span>`}
      <span class="aacts">${have ? btn("Show", { aview: rel }) : ""}${btn(have ? "Edit…" : "Add…", { afile: rel })}</span>${have && rel in st.files ? ` ${badge("changed", "warn")}` : ""}`);
  };
  const srcLine = src.kind === "ipsw" && src.url === "latest" ? '<span class="muted">Apple\'s newest restore image this Mac can run</span>'
    : src.kind === "iso" && !src.url && !src.index && !src.file ? '<span class="muted">no download: a user-supplied ISO (<code>WJTEST_WIN_ISO=&lt;file&gt; wjtest vm create &lt;name&gt;</code>)</span>'
    : src.url ? `<a href="${esc(src.url)}" target="_blank" rel="noopener" class="mono">${esc(src.url)}</a>`
    : src.index ? `newest <code>${esc(src.pattern)}</code> at <a href="${esc(src.index)}" target="_blank" rel="noopener" class="mono">${esc(src.index)}</a>`
      : src.file ? `<code>${esc(src.file)}</code> <span class="muted">(a file on this node)</span>` : '<span class="muted">none</span>';
  const desks = Object.keys(bp.manifest.desktops || {});
  const defName = fitName(st.name, st.desktop);
  const hooks = ["hooks/before-desktop.sh", "hooks/after-base.sh"].filter(hasFile).length;
  const noDesk = st.desktop === "console";
  // Windows and macOS: their own desktop, installed unattended; no Linux base to shape.
  const osName = { windows: "Windows", macos: "macOS" }[sys.os || "linux"] || "";
  const baseChanged = layerHas(["system"]) || Object.keys(st.files).some((r) => r.startsWith("hooks/"));
  const baseOpen = st.baseOpen ?? baseChanged;
  const baseSummary = [sys.family, `${(sys.packages || []).length || "no"} extra package${(sys.packages || []).length === 1 ? "" : "s"}`,
    `${(sys.repos || []).length || "no"} extra repositor${(sys.repos || []).length === 1 ? "y" : "ies"}`, `${hooks || "no"} hook${hooks === 1 ? "" : "s"}`].filter(Boolean).join(" · ");
  const card = (n, title, sub, body, side = "") => `<section class="acard"><header class="ahead"><span class="anum">${n}</span>
      <div class="atitle"><h2>${title}</h2>${sub ? `<p>${sub}</p>` : ""}</div>${side ? `<div class="aside">${side}</div>` : ""}</header>${body}</section>`;
  const verified = bp.verified?.date ? badge(`verified ${bp.verified.date}`, "ok") : '<span class="muted">not verified yet</span>';
  $main.innerHTML = `<a class="back" href="${hubBack()}">← Machines</a>${pageHead("Add a machine", { small: onNode() })}
    <div class="addpage">
    ${startCard()}
    ${card(2, "Blueprint", "The operating system it starts from", `
      ${bpPicker()}
      <div class="abig" style="margin-top:10px"><span class="muted">${bp.builtin ? "built in" : bp.extends ? `custom, on ${esc(bp.extends)}` : "custom"} · <a href="${bpLink(st.name)}">its blueprint</a></span></div>
      ${bp.verified?.notes ? `<p class="muted anote">${esc(bp.verified.notes)}</p>` : ""}
      <div class="ainset">
        ${row("Source", `<span class="muted">${esc(src.kind || "cloud-image")}</span> ${srcLine}${chg(["source"])}
          <div class="muted asmall">${src.sha256 ? `pinned: sha256 <code>${esc(src.sha256.slice(0, 16))}…</code> (another file is refused)` : src.sha256_url ? `checked against <a href="${esc(src.sha256_url)}" target="_blank" rel="noopener">the distribution's checksums</a>` : "not pinned: the newest file at that address"}</div>`)}
        ${row("wjtest tools", `${esc({ "cloud-init": "Installed automatically during the build (cloud-init)", unattended: "Installed automatically during the build (unattended install)" }[m.access?.kind || "cloud-init"] || m.access?.kind)}
          <span class="muted">· the tester user, SSH key and base script</span>`)}
      </div>
      <div class="row aacts">${btn("Use another source…", { asource: "1" })}${src.url ? btn("Copy address", { acopy: src.url }) : ""}${pv.user_data ? btn("Show user-data", { aud: "1" }) : ""}</div>`, verified)}
    ${osName ? card(3, "Desktop", "What runs on its screen", `<p class="muted">${osName}'s own, set up by the unattended install: the <code>tester</code> user logs in automatically.</p>
      ${sys.os === "macos" ? `<label class="opt"><input type="checkbox" id="f-byhand"${st.byHand ? " checked" : ""}><span>Set it up by hand
        <small class="muted">macOS installs by itself; then Setup Assistant on its screen is completed manually (any choices, an Apple Account optional), and one line in Terminal lets wjtest in</small></span></label>` : ""}`) : card(3, "Desktop", "What runs on its screen", `
      ${desks.length || (sys.os || "linux") !== "windows" ? `<div class="abig"><select id="f-desktop">${desks.map((d) => `<option value="${esc(d)}"${d === st.desktop ? " selected" : ""}>${esc(bp.manifest.desktops[d].description || d)}</option>`).join("")}
          ${(sys.os || "linux") !== "windows" ? `<option value="console"${st.desktop === "console" ? " selected" : ""}>No desktop (console only)</option>` : ""}</select></div>` : '<p class="muted">This blueprint has no desktops.</p>'}
      ${noDesk ? `<p class="muted anote">Boots to a text console: SSH, the browser's terminal and <code>wjtest run</code> work on it; checks and session hooks need a desktop.
          Its base builds in minutes (no desktop to download).</p>` : ""}
      ${st.desktop && !noDesk ? `<div class="arows">
        ${row("Packages", `${chips(dsk.packages)} ${edit(["desktops", st.desktop, "packages"], "the desktop's packages")}${chg(["desktops", st.desktop, "packages"])}`)}
        ${row("Login", `<code>${esc(dsk.dm || "-")}</code> ${edit(["desktops", st.desktop, "dm"], "the display manager")}<span class="muted"> logs in to </span><code>${esc(dsk.default || "-")}</code> ${edit(["desktops", st.desktop, "default"], "the default session")}${chg(["desktops", st.desktop, "dm"], ["desktops", st.desktop, "default"])}`)}
        ${row("Sessions", `<span class="muted">X11</span> <code>${esc(dsk.x11 || "-")}</code> ${edit(["desktops", st.desktop, "x11"], "the X11 session")} <span class="muted">· Wayland</span> <code>${esc(dsk.wayland || "-")}</code> ${edit(["desktops", st.desktop, "wayland"], "the Wayland session")}${chg(["desktops", st.desktop, "x11"], ["desktops", st.desktop, "wayland"])}`)}
        ${fileRow(dsk.script || `desktops/${st.desktop}/desktop.sh`, "Script", "none: runs after the desktop's packages")}</div>` : ""}`)}
    ${osName ? "" : `<details class="acard abase"${baseOpen ? " open" : ""}><summary class="ahead"><span class="anum">4</span>
        <div class="atitle"><h2>Base</h2><p>${esc(baseSummary)}</p></div><div class="aside">${baseChanged ? badge("changed", "warn") : ""}<span class="achev">›</span></div></summary>
      <div class="arows">
        ${row("Packages", `${chips(sys.packages, "none besides the desktop's")} ${edit(["system", "packages"], "packages")}${chg(["system", "packages"])}`)}
        ${row("Repositories", `${(sys.repos || []).length ? `<pre class="log addpre" data-lang="shell">${esc((sys.repos || []).join("\n"))}</pre>` : '<span class="muted">none extra</span>'} ${edit(["system", "repos"], "repositories")}${chg(["system", "repos"])}`)}
        ${row("Base script", `<code>base.sh</code> <span class="muted">${esc(pv.base_script_from === "wjtest" ? "wjtest's: repositories, packages, desktop, hooks" : `from ${pv.base_script_from}`)}</span> <span class="aacts">${btn("Show", { abase: "1" })}</span>`)}
        ${fileRow("hooks/before-desktop.sh", "Before the desktop", "no hook: would run after the repositories, before any package")}
        ${fileRow("hooks/after-base.sh", "After the base", "no hook: would run last, before the clean-up")}
      </div></details>`}
    ${lastCards(osName ? 4 : 5, defName, sys, sys.os === "windows" && bp.kind === "unattended" ? "windows" : osName ? "" : sys.family, st.name, st.name, osName ? "" : noDesk ? "no desktop" : st.desktop)}
    <div class="afoot"><div class="afootinfo">${addChanged() ? `<span class="achanged">${badge("changed", "warn")} <span class="muted">saved as a custom blueprint, a layer on ${esc(st.name)}</span></span>
        ${btn("Undo changes", { areset: "1" })}${btn("Save as my blueprint…", { asave: "1" })}` : `<span class="muted">${esc(bp.description || st.name)}${st.desktop ? ` · ${esc(noDesk ? "console only" : st.desktop)}` : ""} · builds in ${noDesk ? "a few minutes" : "20–60 min"}</span>`}
      </div><div class="afootbtns">${btn("Add only", { add: "0", title: "Add it now, build it later" })}${btn("Add and build", { add: "1" }, "primary")}</div></div>
    </div>`;
  wireAddPage();
  document.getElementById("f-desktop")?.addEventListener("change", (ev) => addLoad(st.name, ev.target.value));
  $main.querySelector("details.abase")?.addEventListener("toggle", (ev) => { st.baseOpen = ev.target.open; });
}

async function addClick(ev) {
  const b = ev.target.closest("button");
  if (!b) return;
  if (b.dataset.astart) {
    addState.start = b.dataset.astart;
    addRender();
    if (addState.start === "image" && !addState.custom?.found) document.getElementById("c-src")?.focus();
    return;
  }
  if (b.dataset.clook) { await customClick(b); return; }
  if (b.dataset.cclear) {
    addState.custom = null;
    addState.baseOpen = undefined;
    customRender();
    document.getElementById("c-src")?.focus();
    return;
  }
  if (b.dataset.abp) { if (b.dataset.abp !== addState.name) { addTyped(); await addLoad(b.dataset.abp); } return; }
  const st = addState, bp = st.bp, dd = b.dataset;
  const m = deepMerge(bp.manifest, st.layer);
  const showText = (title, text, lang = "") => dialog(title, `<pre class="log" style="max-height:60vh"${lang ? ` data-lang="${lang}"` : ""}>${esc(text)}</pre>`, { submit: "", wide: true });
  if (dd.acopy) { await copyText(dd.acopy); return; }
  if (dd.aud) {
    // The files it carries, decoded under it (they travel as base64 in write_files).
    const files = [];
    const ud = bp.preview.user_data.replace(/\{path: ([^,]+), (?:permissions: '([0-7]+)', )?encoding: b64, content: ([A-Za-z0-9+/=]+)\}/g, (all, path, mode, b64) => {
      let text = "";
      try { text = new TextDecoder().decode(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))); } catch (_) { text = "(not text)"; }
      files.push(`# ---- ${path}${mode ? ` (${mode})` : ""} ----\n${text.trimEnd()}`);
      return `{path: ${path}${mode ? `, permissions: '${mode}'` : ""}, encoding: b64, content: <${text.length} bytes, below>}`;
    });
    await showText("user-data (cloud-init) for this machine", `${ud}\n# The files it writes, decoded:\n\n${files.join("\n\n")}` +
      (addChanged() ? "\n\n# (as the blueprint is saved: changes are not included until it is)" : ""), "yaml");
    return;
  }
  if (dd.abase) { await showText("The base script", bp.preview.base_script, "shell"); return; }
  if (dd.aview) {
    const text = dd.aview in st.files ? st.files[dd.aview] : await api(`/blueprints/${encodeURIComponent(st.name)}/files/${dd.aview}`);
    await showText(dd.aview, text, cmMode(dd.aview) || "");
    return;
  }
  if (dd.afile) {
    const rel = dd.afile;
    const cur = rel in st.files ? st.files[rel] || "" : bp.files.includes(rel) ? await api(`/blueprints/${encodeURIComponent(st.name)}/files/${rel}`) : "#!/bin/sh\n# Runs as root in the machine being built.\nset -eu\n";
    const f = await dialog(rel, `<p class="muted" style="margin:0">Runs as root inside the machine while its base is built. It's told the blueprint and
      desktop in <code>/usr/local/share/wjtest-blueprint/blueprint.env</code>, and finds the blueprint's <code>files/</code> beside it.</p>
      <textarea name="text" rows="18" class="mono" style="width:100%" data-code="${esc(cmMode(rel) || "shell")}">${esc(cur)}</textarea>
      ${bp.files.includes(rel) || rel in st.files ? '<label class="opt"><input type="checkbox" name="remove"><span>Remove it</span></label>' : ""}`, { submit: "Keep", wide: true });
    if (!f) return;
    st.files[rel] = f.remove ? null : f.text;
    if (rel.startsWith("desktops/") && !f.remove) layerSet(["desktops", st.desktop, "script"], rel);
    addRender();
    return;
  }
  if (dd.aedit) {
    const path = dd.aedit.split(".");
    const cur = path.reduce((o, k) => (o ? o[k] : undefined), m);
    const isList = Array.isArray(cur) || ["packages", "repos"].includes(path[path.length - 1]);
    const f = await dialog(`Change ${path[path.length - 1]}`, isList
      ? `<p class="muted" style="margin:0">${path[1] === "repos" ? "One command per line, run as root before any package (to add a repository)." : "Package names, separated by spaces or new lines."}</p>
         <textarea name="v" rows="8" class="mono" style="width:100%" data-code="${path[1] === "repos" ? "shell" : "text/plain"}"${path[1] === "repos" ? "" : ' data-lines="0"'}>${esc((cur || []).join(path[1] === "repos" ? "\n" : " "))}</textarea>`
      : `<input name="v" class="text" style="width:100%" value="${esc(cur || "")}">`, { submit: "Keep" });
    if (!f) return;
    const v = isList ? f.v.split(path[1] === "repos" ? /\n/ : /\s+/).map((x) => x.trim()).filter(Boolean) : f.v.trim();
    layerSet(path, v);
    addRender();
    return;
  }
  if (dd.asource) {
    const f = await dialog("Another source", `<p class="muted" style="margin:0">A cloud image (a disk with cloud-init in it): an http(s) address, or a file on this node.
      An installer ISO goes through Custom image instead.</p>
      ${field("Address or path", '<input name="v" class="text" style="width:100%" placeholder="https://…/image.qcow2  or  /path/on/the/node.qcow2" autocomplete="off">')}
      <label class="opt"><input type="checkbox" name="pin" checked><span>Pin it <small class="muted">(only this exact file: its sha256, when wjtest can read it now)</small></span></label>`, { submit: "Check" });
    if (!f || !f.v.trim()) return;
    const v = f.v.trim();
    try {
      const r = await api("/blueprints/source", { method: "POST", body: v.startsWith("/") ? { file: v } : { url: v } });
      const source = { kind: "cloud-image", ...(r.file ? { file: r.file } : { url: r.url }), ...(f.pin && r.sha256 ? { sha256: r.sha256 } : {}) };
      // A new source replaces the old one whole (url, index and file don't mix).
      st.layer.source = source;   // replaces the original's whole (blueprints.load)
      toast(`${r.name}: ${sizeTxt(r.size || 0)}${r.format ? `, ${r.format}` : ""}${r.sha256 ? ", pinned" : f.pin ? " (not pinned: wjtest can't read it yet; the build records its hash)" : ""}`);
      addRender();
    } catch (e) { toast(e.message, true); }
    return;
  }
  if (dd.areset) { st.layer = { blueprint: { extends: st.name } }; st.files = {}; addRender(); return; }
  if (dd.asave) { await addSave(); return; }
}

// A machine's suggested name, <blueprint>-<desktop>, within the 48 characters a name may have.
function fitName(base, desktop) {
  const tail = desktop ? `-${desktop}` : "";
  const head = base.replace(/[^a-z0-9.-]/g, "-").slice(0, 48 - tail.length).replace(/[-.]+$/, "");
  return `${head}${tail}`;
}

// Custom image: any distribution's cloud image as the user's own
// blueprint. wjtest looks inside it (virt-inspector) and suggests the values; for a package
// manager it doesn't know, the commands are the blueprint's, pre-filled where it can.
const PKG_FIELDS = [["install", "Install", "the packages are added after it", "pacman -S --noconfirm --needed"],
  ["refresh", "Refresh", "run before installing", "pacman -Sy --noconfirm"], ["clean", "Clean up", "run after installing", "pacman -Scc --noconfirm"],
  ["list", "List", "prints \"name version\" lines: the base's package list", "pacman -Q"],
  ["tools", "wjtest's tools", "rsync and Python under its names (a console machine)", "rsync python"],
  ["desktop_tools", "Desktop tools", "for a desktop: rsync, Python, xterm, xdotool, wmctrl, xprop, xwininfo, xdpyinfo, ImageMagick", ""],
  ["admin_group", "Admin group", "the group the tester user is put in (sudo)", "wheel"]];
function customState() {
  addState.custom ??= { src: "", busy: false, found: null, name: "", description: "", family: "apt", system: {}, closest: "", desktop: "", access: "", firmware: "auto" };
  return addState.custom;
}
// The image a Look inside was about: the box's address, or nothing once it says another.
const foundSrc = (f) => f?.source?.url || f?.source?.file || "";
function customForget(cs) {
  // What Look inside suggested goes with it (what the person wrote stays).
  if (cs.name === cs.found?.name) cs.name = "";
  if (cs.description === cs.found?.description) cs.description = "";
  cs.found = null;
}
function customRead() {
  const cs = customState(), v = (id) => document.getElementById(id)?.value.trim();
  if (!document.getElementById("c-src")) return cs;
  cs.name = v("c-name") ?? cs.name; cs.description = v("c-desc") ?? cs.description;
  cs.src = v("c-src");
  if (cs.found && cs.src !== foundSrc(cs.found)) customForget(cs);
  cs.family = v("c-fam") || cs.family; cs.closest = v("c-closest") ?? cs.closest; cs.desktop = v("c-desktop") || cs.desktop;
  cs.access = v("c-access") || cs.access;
  cs.firmware = v("c-fw") || cs.firmware;
  for (const [k] of PKG_FIELDS) {
    const x = v(`c-${k}`);
    if (x !== undefined) cs.system[k] = k.endsWith("tools") ? x.split(/[\s,]+/).filter(Boolean) : x;
  }
  return cs;
}
// The images already in Downloads, to pick from instead of typing a path (once per visit).
const IMAGE_EXT = /\.(iso|qcow2|img|raw|vmdk|vdi|vhdx?|ova|xz|gz|zst|bz2)$/i;
async function customDownloads() {
  addState.dlFiles = [];
  const dl = await api("/downloads").catch(() => null);
  if (!dl) return;
  addState.dlFiles = (dl.files || []).filter((x) => !x.partial && IMAGE_EXT.test(x.name)).map((x) => ({ ...x, path: `${dl.dir}/${x.name}` }));
  if (addState.start === "image" && addState.dlFiles.length && !addState.custom?.found && !addState.custom?.busy) {
    customRead();
    customRender();
  }
}

// A machine from a blueprint that's installed by hand (a disk image: bootstrap) or taken as it
// is (plain: a disk image, or an ISO booting on a blank disk): the same cards, with what the
// install decides said so.
function byHandRender() {
  const st = addState, bp = st.bp, m = bp.manifest, src = m.source || {}, byHand = bp.kind === "bootstrap";
  const iso = !byHand && src.kind === "iso";
  const desks = Object.keys(m.desktops || {});
  const srcLine = src.url ? `<a href="${esc(src.url)}" target="_blank" rel="noopener" class="mono">${esc(src.url)}</a>`
    : src.file ? `<code>${esc(src.file)}</code> <span class="muted">(a file on this node)</span>` : '<span class="muted">none</span>';
  $main.innerHTML = `<a class="back" href="${hubBack()}">← Machines</a>${pageHead("Add a machine", { small: onNode() })}
    <div class="addpage">
    ${startCard()}
    ${acardHtml(2, "Blueprint", "The operating system it starts from", `
      ${bpPicker()}<div class="abig" style="margin-top:10px"><span class="muted">custom · <a href="${bpLink(st.name)}">its blueprint</a></span></div>
      <div class="ainset">
        ${arow("Source", `<span class="muted">${esc(src.kind === "iso" ? "installer ISO" : "disk image")}</span> ${srcLine}
          <div class="muted asmall">${src.sha256 ? `pinned: sha256 <code>${esc(src.sha256.slice(0, 16))}…</code>` : "not pinned"}</div>`)}
        ${arow("wjtest tools", byHand ? "Installed manually: after installing the OS in its screen, run the setup command shown there"
          : iso ? "Not installed. Install them later from the machine's menu (Install wjtest tools), or not at all: the VM's screen works without them." : "Not installed: screen access only")}
      </div>`)}
    ${acardHtml(3, "Desktop", "What runs on its screen", `<p class="muted anote" style="margin-top:0">${byHand
      ? `Determined by the installed system: the setup command records its display manager and sessions${desks.length ? ` (an earlier install reported ${desks.map(esc).join(", ")})` : ""}.`
      : iso ? "Determined by the installed system. Installing wjtest tools later records its display manager and sessions." : "Determined by the disk. No wjtest tools are installed."}</p>`)}
    ${acardHtml(4, "Base", byHand ? "Recorded by the setup command" : iso ? "A blank disk booting the ISO" : "The disk as it is", `<p class="muted anote" style="margin-top:0">${byHand
      ? `wjtest adds its setup when it knows the package manager${m.system?.family ? ` (this blueprint says ${esc(m.system.family)})` : ""}; otherwise the machine has SSH and nothing more of wjtest's.`
      : iso ? ISO_BASE_NOTE : `No wjtest tools are installed.${m.system?.firmware ? ` Firmware: ${esc(m.system.firmware)}.` : ""}`}</p>`)}
    ${lastCards(5, fitName(st.name, st.desktop), m.system || {}, "", st.name, st.name, "")}
    <div class="afoot"><div class="afootinfo"><span class="muted">${esc(bp.description || st.name)} · ${byHand ? "installed manually on its screen (Add and build opens it)" : iso ? "starts shortly, then its screen opens" : "ready in about a minute"}</span>
      </div><div class="afootbtns">${btn("Add only", { add: "0", title: "Add it now, build it later" })}${btn(iso ? "Add and start" : "Add and build", { add: "1" }, "primary")}</div></div>
    </div>`;
  wireAddPage();
}
const ISO_BASE_NOTE = `Its screen opens here: install the system manually, save a layer at any point
  (a VM's Save as layer, once it is installed on the disk), and start again from any saved layer.`;

// Step 1: what the machine is made from. Until it's chosen, the later steps show as headings.
const START_ICONS = {
  // A blueprint: a drawing sheet with a ruled plan on it.
  blueprint: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" rx="2.5"/>
    <path d="M3.5 9h17M9 9v11.5M12 13h5.5M12 16.5h3.5"/></svg>`,
  // An image: a disc (an ISO), the same shape as a disk image's platter.
  image: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.5"/>
    <path d="M12 3.5a8.5 8.5 0 0 1 8.5 8.5"/></svg>`,
  // A container image of one's own: a box.
  container: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/></svg>`,
};
// A start-from tile (the Add pages' step 1): its icon, title, what it is, examples.
export const startTile = (attr, cur, v, icon, title, sub, eg) => `<button type="button" class="atile${cur === v ? " on" : ""}" data-${attr}="${v}" aria-pressed="${cur === v}">
    <span class="aticon">${START_ICONS[icon]}</span>
    <span class="attext"><strong>${title}</strong><span class="atsub">${sub}</span>${eg ? `<span class="ateg">${eg}</span>` : ""}</span>
    <span class="atcheck" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg></span></button>`;
function startCard() {
  const st = addState;
  const tile = (v, title, sub, eg) => startTile("astart", st.start, v, v, title, sub, eg);
  return acardHtml(1, "Start from", "", `<div class="atiles small">
    ${tile("blueprint", "A blueprint", "built-in or custom", "")}
    ${tile("image", "Custom image", "An installer ISO, a disk image or a cloud image", "")}</div>`);
}
export const dimCard = (n, title, sub) => `<section class="acard adim"><header class="ahead"><span class="anum">${n}</span>
    <div class="atitle"><h2>${title}</h2><p>${sub}</p></div></header></section>`;
// The Add machine page's shared parts: the Machine card (the same whatever it's made from) and
// the blueprint list.
export const acardHtml = (n, title, sub, body, side = "") => `<section class="acard"><header class="ahead"><span class="anum">${n}</span>
    <div class="atitle"><h2>${title}</h2>${sub ? `<p>${sub}</p>` : ""}</div>${side ? `<div class="aside">${side}</div>` : ""}</header>${body}</section>`;
export const afld = (label, html, hint = "") => `<label class="afld"><span>${label}</span>${html}${hint ? `<small class="muted">${hint}</small>` : ""}</label>`;
export const arow = (label, value) => `<div class="arow"><div class="alabel">${label}</div><div class="avalue">${value}</div></div>`;
const HW_HINT = { modern: "virtio disk, network and display: fast; needs the system's virtio drivers (current Linux has them)",
  compatible: "a SATA disk, an e1000 network card, a standard VGA: what nearly every installer finds without drivers",
  custom: "each part chosen below; it can be changed later on the VM's Hardware tab" };
// The Machine card, last: by then its name can be suggested from what it's made from (and
// follows that until the user writes their own).
function machineCard(defName, sys = {}, n = 5) {
  const st = addState, nameVal = document.getElementById("f-name")?.value;
  const kept = (id) => esc(document.getElementById(id)?.value || "");
  const iso = st.start === "image" && !!st.custom?.found?.iso;
  // Hardware: legacy (internally "compatible") by default for an ISO (an unfamiliar system finds
  // its disk without drivers), modern otherwise; the blueprint's when it says. Custom: each part
  // chosen, starting from the preset picked before.
  const base = st.hwBase || sys.hardware || (iso ? "compatible" : "modern");
  const hw = st.hardware || base;
  st.hwDefault = base;
  st.hwParts ??= hwPresetParts(base, sys);
  const hwOpt = (v, label, hint) => `<label title="${esc(hint)}"><input type="radio" name="f-hw" value="${v}"${hw === v ? " checked" : ""}>${label}</label>`;
  const part = (k) => { const [label, opts] = HW_PARTS[k]; const cur = st.hwParts[k];
    return `<label class="fld hwfld"><span>${esc(label)}</span><select name="f-hw-${k}">${opts.map(([v, l, h]) =>
      `<option value="${v}" data-hint="${esc(h)}"${v === cur ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>
      <small class="muted hwhint">${esc((opts.find(([v]) => v === cur) || opts[0])[2])}</small></label>`; };
  return acardHtml(n, "Machine", "What it's called and what it gets when it runs", `<div class="afields addmach">
    ${afld("Name", `<input id="f-name" class="text" autocomplete="off" value="${esc(nameVal && st.named ? nameVal : defName)}">`)}
    ${afld("Memory", `<input id="f-memory" class="text" placeholder="${esc(sys.memory || (iso ? "4G" : "6G"))}" value="${kept("f-memory")}">`, iso ? "" : "the blueprint's default when empty")}
    ${afld("Disk", `<input id="f-disk" class="text" placeholder="${esc(sys.disk || "32G")}" value="${kept("f-disk")}">`, "grows as it's used")}
    ${afld("CPUs", `<input id="f-cpus" class="text" inputmode="numeric" placeholder="${esc(String(sys.cpus || (iso ? 2 : 4)))}" value="${kept("f-cpus")}">`)}
    ${archField(st)}</div>
    ${st.desktop === "console" ? "" : `<div class="alook">${appearanceFields(st.look?.theme, st.look?.background, "nl")}</div>`}
    ${sys.os === "macos" ? "" : `<div class="ahw"><span class="alabel">Hardware</span><div class="seg">
      ${hwOpt("modern", "Modern", HW_HINT.modern)}${hwOpt("compatible", "Legacy", HW_HINT.compatible)}${hwOpt("custom", "Custom", HW_HINT.custom)}</div>
      <small class="muted ahwhint">${HW_HINT[hw]}</small></div>
    <div class="hwgrid ahwparts"${hw === "custom" ? "" : " hidden"}>${["disk_bus", "nic", "video"].map(part).join("")}</div>`}`);
}
// A preset's parts, as the daemon has them (qemu.PRESETS; Windows' modern display without GL).
function hwPresetParts(preset, sys = {}) {
  const p = preset === "compatible" ? { disk_bus: "sata", nic: "e1000", video: "std" } : { disk_bus: "virtio", nic: "virtio", video: "virtio-gl" };
  if (sys.os === "windows" && p.video === "virtio-gl") p.video = "virtio";
  return p;
}
// What the Machine card's Hardware says, for adding the machine: the preset, and with Custom
// the parts that differ from it (nothing when it was left alone: the blueprint's).
function hwChoice() {
  const st = addState;
  if (!st.hardware) return {};
  if (st.hardware !== "custom") return { hardware: st.hardware };
  const base = st.hwBase || "modern", def = hwPresetParts(base, addState.bp?.manifest?.system);
  return { hardware: base, ...Object.fromEntries(Object.entries(st.hwParts).filter(([k, v]) => v !== def[k])) };
}
// The blueprints to choose from, as Add image has them: one's own, then by system.
function addListHtml() {
  const st = addState, q = st.filter.trim().toLowerCase();
  const how = { bootstrap: "set up by hand", plain: "as it is" };
  const shown = st.list.filter((b) => !q || `${b.name} ${b.description || ""} ${b.system?.family || ""}`.toLowerCase().includes(q));
  const os = (b) => b.system?.os || "linux";
  const groups = [["Custom", shown.filter((b) => !b.builtin)], ["Linux", shown.filter((b) => b.builtin && os(b) === "linux" && !b.extra)],
    ["Windows", shown.filter((b) => b.builtin && os(b) === "windows")], ["macOS", shown.filter((b) => b.builtin && os(b) === "macos")],
    ["More Linux", shown.filter((b) => b.builtin && os(b) === "linux" && b.extra)]];
  const row = (b) => `<button type="button" class="bprow${b.name === st.name ? " on" : ""}" data-abp="${esc(b.name)}" aria-pressed="${b.name === st.name}">
      <span class="bpradio" aria-hidden="true"></span><span class="bprname"><strong>${esc(b.name)}</strong><small>${esc([b.description || "", how[b.kind] || "", (b.desktops || []).length ? `desktops: ${b.desktops.join(", ")}` : ""].filter(Boolean).join(" · "))}</small></span></button>`;
  return groups.filter(([, l]) => l.length).map(([g, l]) => `<div class="tghead">${g}</div>${l.map(row).join("")}`).join("")
    || `<div class="tempty muted">No blueprint matches “${esc(st.filter.trim())}”.</div>`;
}
const bpPicker = () => `<div class="tbar"><input id="f-filter" class="text" type="search" autocomplete="off" spellcheck="false" placeholder="Find a blueprint" value="${esc(addState.filter)}"></div><div class="tlist bprows">${addListHtml()}</div>`;
// The last steps: an environment (Linux with a tool list or Windows, on this computer), an alias, the
// machine itself, and what it will be in a sentence. family "": no Environment step.
function lastCards(n, defName, sys, family, from, distro, desk) {
  const es = addEs;
  const can = !state.where && ["apt", "dnf", "zypper", "pacman", "windows"].includes(family);
  if (!can) es.env = "";
  Object.assign(es.ps, { family: can ? family : "", distro: distro || "" });
  Object.assign(addState, { from, desk, defName });
  const out = [];
  if (can) out.push(acEnvCard(es, n++));
  out.push(acardHtml(n++, "Alias", "A short name to run it by (optional).", `<div class="afields acfields">${afld("Alias", `<input id="f-alias" class="text" autocomplete="off" spellcheck="false" value="${esc(es.alias)}" placeholder="optional, e.g. work">`,
    `<span id="f-aliasnote">${acAliasNote(es)}</span>`)}</div>`));
  out.push(machineCard(defName, sys, n++));
  out.push(acardHtml(n, "Review", "", '<p class="acsays" id="f-says"></p>'));
  return out.join("\n");
}
function addSays() {
  const st = addState, es = addEs, env = document.getElementById("ac-env") ? acEnvName(es) : "", a = es.alias.trim();
  const name = document.getElementById("f-name")?.value.trim() || st.defName;
  return `<strong>${esc(name)}</strong>, from <strong>${esc(st.from)}</strong>${st.desk ? ` with ${st.desk === "no desktop" ? "no desktop" : `the ${esc(st.desk)} desktop`}` : ""}${es.env && document.getElementById("ac-env")
    ? `, and the tools in <strong>${esc(env || "a new environment")}</strong>` : ""}${a ? `, run as <strong>${esc(a)}</strong>` : ""}.${env ? " The machine is built first, then its tools." : ""}`;
}
function wireAddPage() {
  const st = addState;
  const rows = $main.querySelector(".bprows"), fi = document.getElementById("f-filter");
  if (rows) {
    if (st.rowsTop !== undefined) rows.scrollTop = st.rowsTop;
    else rows.querySelector(".bprow.on")?.scrollIntoView({ block: "nearest" });
    rows.addEventListener("scroll", () => { st.rowsTop = rows.scrollTop; });
    fi.addEventListener("input", () => { st.filter = fi.value; rows.innerHTML = addListHtml(); rows.scrollTop = 0; });
  }
  const es = addEs, says = () => {
    addTyped();
    const el = document.getElementById("f-says"), no = document.getElementById("f-aliasnote");
    if (el) el.innerHTML = addSays();
    if (no) no.innerHTML = acAliasNote(es);
  };
  ["f-alias", "f-name"].forEach((id) => document.getElementById(id)?.addEventListener("input", says));
  document.getElementById("ac-env")?.addEventListener("change", (ev) => { es.env = ev.target.value; addAgain(); });
  document.getElementById("ac-envname")?.addEventListener("input", (ev) => { es.envName = ev.target.value.trim(); es.named = !!es.envName; says(); });
  const tp = document.getElementById("ac-tools");
  if (tp) wireToolPicker(tp, es.ps);
  says();
  // Hardware: its hint follows (no redraw: what's typed elsewhere stays).
  $main.querySelectorAll("[name=f-hw-disk_bus], [name=f-hw-nic], [name=f-hw-video]").forEach((x) => x.addEventListener("change", () => {
    st.hwParts[x.name.slice(5)] = x.value;
    x.closest(".hwfld").querySelector(".hwhint").textContent = x.selectedOptions[0]?.dataset.hint || "";
  }));
  $main.querySelectorAll("[name=f-hw]").forEach((r) => r.addEventListener("change", () => {
    // Custom starts from the preset picked before it; a preset sets the parts it stands for.
    if (r.value === "custom") st.hwBase = st.hardware && st.hardware !== "custom" ? st.hardware : (st.hwBase || st.hwDefault || "modern");
    else { st.hwBase = r.value; st.hwParts = hwPresetParts(r.value, addState.bp?.manifest?.system); }
    st.hardware = r.value;
    const parts = $main.querySelector(".ahwparts");
    if (parts) {
      parts.hidden = r.value !== "custom";
      for (const [k, v] of Object.entries(st.hwParts)) {
        const sel = parts.querySelector(`[name=f-hw-${k}]`);
        sel.value = v;
        sel.closest(".hwfld").querySelector(".hwhint").textContent = sel.selectedOptions[0]?.dataset.hint || "";
      }
    }
    const hint = $main.querySelector(".ahw small");
    if (hint) hint.textContent = r.closest("label").title;
  }));
  document.getElementById("f-name")?.addEventListener("input", () => { st.named = true; });
  $main.onclick = (ev) => addClick(ev);
  state.cleanup.push(() => { $main.onclick = null; });
}

// Custom image mode: the same four cards; the Distribution card takes the image, the Desktop
// card borrows a built-in's desktops (apt, dnf) or is console only, the Base card has the
// package family and (other) its commands. Adding creates the blueprint, then the machine.
function customRender() {
  const st = addState, cs = customState(), f = cs.found;
  // What the source is (Look inside says): an installer ISO is installed by hand at one's own
  // pace (a blank disk booting it); a disk image gets in by cloud-init, the bootstrap line, or not at all.
  const isIso = !!f?.iso;
  const accesses = isIso ? ["none"] : ["cloud-init", "bootstrap", "none"];
  if (!accesses.includes(cs.access)) cs.access = (f?.access && accesses.includes(f.access)) ? f.access : accesses[0];
  if (!st.dlFiles) customDownloads();
  const byHand = cs.access === "bootstrap", plain = cs.access === "none", auto = cs.access === "cloud-init";
  const ACC = { "cloud-init": "Install automatically during the build (cloud-init)", bootstrap: "Install manually after installing the OS (setup command)", none: "Don't install: screen access only" };
  const famOf = (b) => b.system?.family;
  const donors = st.list.filter((b) => famOf(b) === cs.family && (b.system?.os || "linux") !== "windows" && (b.desktops || []).length);
  if (cs.family === "other" || !donors.some((b) => b.name === cs.closest)) cs.closest = cs.family === "other" ? "" : (donors.find((b) => b.name === cs.closest) || donors.find((b) => ["debian-13", "fedora-45"].includes(b.name)) || donors[0])?.name || "";
  const donor = st.list.find((b) => b.name === cs.closest);
  const desks = donor ? donor.desktops : [];
  if (!auto || (cs.desktop !== "console" && !desks.includes(cs.desktop))) cs.desktop = auto ? desks[0] || "console" : "console";
  const noDesk = cs.desktop === "console";
  const val = (k) => { const x = cs.system[k]; return Array.isArray(x) ? x.join(" ") : x || ""; };
  const defName = fitName(cs.name || "custom", cs.desktop);
  const baseOpen = st.baseOpen ?? cs.family === "other";
  $main.innerHTML = `<a class="back" href="${hubBack()}">← Machines</a>${pageHead("Add a machine", { small: onNode() })}
    <div class="addpage">
    ${startCard()}
    ${acardHtml(2, "Image", "The file it starts from: an installer ISO, a disk image or a cloud image", `
      <div class="cimg">${afld("Image", `<input id="c-src" class="text" value="${esc(cs.src)}" placeholder="https://…/installer.iso   or   /path/on/this/node.qcow2" autocomplete="off">`,
        "an http(s) address is downloaded into Downloads")}${btn(cs.busy ? "Looking…" : "Look inside", { clook: "1" }, cs.found ? "" : "primary")}${cs.src || cs.found ? btn("Clear", { cclear: "1", title: "Start again with another image" }) : ""}</div>
      ${(st.dlFiles || []).length && !f && !cs.busy ? `<div class="abig cdl"><select id="c-dlpick"><option value="">or one already in Downloads…</option>
        ${st.dlFiles.map((x) => `<option value="${esc(x.path)}">${esc(x.name)} (${gb(x.bytes)})</option>`).join("")}</select></div>` : ""}
      ${cs.busy ? `<div class="anote clooking"><span class="muted">${cs.src.startsWith("/") ? "Looking inside it…" : "Downloading it, then looking inside…"}</span><span id="c-dl"></span></div>` : ""}
      <div class="ainset">
        ${f ? arow("Found", f.iso ? `<strong>an installer ISO</strong> <span class="muted">· <code>${esc(f.image)}</code> ${sizeTxt(f.size || 0)}, pinned · boots ${f.firmware === "uefi" ? "UEFI (and maybe BIOS)" : "BIOS only"}</span>`
          : `<strong>${esc(f.description || f.distro || "a Linux system")}</strong> <span class="muted">· ${esc(f.package_management || "no package manager found")}${f.cloud_init ? " · cloud-init" : " · no cloud-init"} · ${esc(f.firmware || "")} · <code>${esc(f.image)}</code> ${sizeTxt(f.size || 0)}, pinned</span>`)
          : arow("Found", '<span class="muted">nothing yet: Look inside reads the image (without starting it) and says what it is</span>')}
        ${!f ? "" : isIso ? arow("Firmware", `<select id="c-fw">${[["auto", `Auto: ${f.firmware === "uefi" ? "UEFI" : "BIOS"}, from the ISO`], ["uefi", "UEFI"], ["bios", "BIOS"]]
            .map(([v, l]) => `<option value="${v}"${v === cs.firmware ? " selected" : ""}>${l}</option>`).join("")}</select>`)
            + arow("wjtest tools", "Not installed. Install them later from the machine's menu (Install wjtest tools), or not at all: the VM's screen works without them.")
          : arow("wjtest tools", `<select id="c-access">${accesses.map((a) => `<option value="${a}"${a === cs.access ? " selected" : ""}>${esc(ACC[a])}</option>`).join("")}</select>`)}
        ${f ? arow("Blueprint", `<div class="cname"><input id="c-name" class="text" value="${esc(cs.name)}" placeholder="its name, e.g. arch" autocomplete="off">
          <input id="c-desc" class="text" value="${esc(cs.description)}" placeholder="description" autocomplete="off"></div>
          <div class="muted asmall">saved with the machine; more machines from it: Add machine → A blueprint${isIso ? " (one of this name from the same ISO is used again)" : ""}</div>`) : ""}
      </div>`, f ? badge(f.family === "other" ? `${f.package_management || "unknown"}: by the blueprint` : `${f.family}: known`, f.family === "other" ? "warn" : "ok") : "")}
    ${!f ? dimCard(3, "Desktop", "after Look inside") + dimCard(4, "Base", "after Look inside") + dimCard(5, "Machine", "after Look inside") : ""}
    ${!f ? "" : isIso ? acardHtml(3, "Desktop", "What runs on its screen", '<p class="muted anote" style="margin-top:0">Determined by the installed system. Installing wjtest tools later records its display manager and sessions.</p>')
      + acardHtml(4, "Base", "A blank disk booting the ISO", `<p class="muted anote" style="margin-top:0">${ISO_BASE_NOTE}</p>`)
      : !auto ? acardHtml(3, "Desktop", "What runs on its screen", `<p class="muted anote" style="margin-top:0">${byHand
      ? "Determined by the installed system: the setup command records its display manager and sessions in the blueprint (none: a console machine)."
      : "Determined by the disk. No wjtest tools are installed: screen access only (no SSH, no checks)."}</p>`) : acardHtml(3, "Desktop", "What runs on its screen", `
      <div class="abig"><select id="c-desktop">${desks.map((d) => `<option value="${esc(d)}"${d === cs.desktop ? " selected" : ""}>${esc(d)}</option>`).join("")}
        <option value="console"${noDesk ? " selected" : ""}>No desktop (console only)</option></select>
        ${cs.family !== "other" && donors.length ? `<span class="muted">as</span><select id="c-closest">${donors.map((b) => `<option value="${esc(b.name)}"${b.name === cs.closest ? " selected" : ""}>${esc(b.description || b.name)}</option>`).join("")}</select>` : ""}</div>
      <p class="muted anote">${cs.family === "other" ? "Console only for now: a desktop on this distribution is written into its blueprint (its packages, display manager and sessions) once it exists."
        : noDesk ? "Boots to a text console: SSH, the browser's terminal and <code>wjtest run</code> work on it."
          : `Its packages, display manager and sessions are ${esc(cs.closest)}'s: edit them in the blueprint if this distribution names them differently.`}</p>`)}
    ${!f || isIso ? "" : !auto ? acardHtml(4, "Base", byHand ? "Recorded by the setup command" : "The disk as it is", `<p class="muted anote" style="margin-top:0">${byHand
      ? "The setup command records which package manager it has. wjtest adds its setup (session, tools) when it knows it (apt, dnf, or the blueprint's own commands, which can be added later); otherwise the machine gets SSH access only."
      : "No wjtest tools are installed. Its firmware: " + esc(f?.firmware || "guessed from its partition table when it's built") + "."}</p>`) : ""}
    ${!f || isIso || !auto ? "" : `<details class="acard abase"${baseOpen ? " open" : ""}><summary class="ahead"><span class="anum">4</span>
        <div class="atitle"><h2>Base</h2><p>${esc(cs.family === "other" ? "installs with its own commands" : `${cs.family}: as wjtest knows it`)}</p></div><div class="aside"><span class="achev">›</span></div></summary>
      <div class="arows">
        ${arow("Package family", `<select id="c-fam">${[["apt", "apt (Debian, Ubuntu, …)"], ["dnf", "dnf (Fedora, RHEL, …)"], ["other", "other: its own commands"]].map(([v, l]) => `<option value="${v}"${v === cs.family ? " selected" : ""}>${l}</option>`).join("")}</select>`)}
        ${cs.family === "other" ? PKG_FIELDS.map(([k, label, hint, ph]) => arow(label, `<input id="c-${k}" class="text cwide mono" value="${esc(val(k))}" placeholder="${esc(ph)}" autocomplete="off"><div class="muted asmall">${hint}</div>`)).join("")
          + '<p class="muted anote">These run as root inside the machine while it\'s built, never on this computer. Leave Install empty if the image already has rsync and Python.</p>' : ""}
      </div></details>`}
    ${f ? `${lastCards(5, defName, {}, auto ? cs.family : "", cs.name || "the image", "", auto ? (noDesk ? "no desktop" : cs.desktop) : "")}
    <div class="afoot"><div class="afootinfo"><span class="muted">${esc(cs.name ? `the blueprint ${cs.name}, then the machine` : "the image as a blueprint, then the machine")} · ${isIso ? "starts shortly, then its screen opens" : byHand ? "installed manually on its screen (Add and build opens it)" : plain ? "ready in about a minute" : `builds in ${noDesk ? "a few minutes" : "20–60 min"}`}</span>
      </div><div class="afootbtns">${btn("Add only", { add: "0", title: "Add it now, build it later" })}${btn(isIso ? "Add and start" : "Add and build", { add: "1" }, "primary")}</div></div>` : ""}
    </div>`;
  wireAddPage();
  for (const id of ["c-fam", "c-closest", "c-desktop", "c-access"]) document.getElementById(id)?.addEventListener("change", () => { customRead(); customRender(); });
  // One already in Downloads: looked inside straight away.
  document.getElementById("c-dlpick")?.addEventListener("change", (ev) => {
    if (!ev.target.value) return;
    document.getElementById("c-src").value = ev.target.value;
    customClick({ dataset: { clook: "1" } });
  });
  // Another address: what was found about the old one goes (and the choices follow the new one).
  // Not when leaving it for a button (Look inside, Add): a redraw then would swallow the click,
  // and the buttons read the box themselves.
  document.getElementById("c-src").addEventListener("focusout", (ev) => {
    if (ev.relatedTarget?.closest?.("button")) return;
    const before = customState().src;
    customRead();
    if (customState().src !== before) customRender();
  });
  // The machine's name follows its blueprint's until the user writes their own.
  document.getElementById("c-name")?.addEventListener("input", (ev) => {
    const name = document.getElementById("f-name");
    if (name && !st.named) name.value = fitName(ev.target.value.trim() || "custom", cs.desktop);
  });
  $main.querySelector("details.abase")?.addEventListener("toggle", (ev) => { st.baseOpen = ev.target.open; });
}
async function customClick(b) {
  const cs = customRead();
  if (!b.dataset.clook || !cs.src || cs.busy) return;
  cs.busy = true;
  customRender();
  // Its download's bar while the request waits (an image already downloaded has none).
  const watch = setInterval(async () => {
    try {
      const x = (await api("/downloads/active")).find((a) => a.url === cs.src);
      const el = document.getElementById("c-dl");
      if (el && !el.matches(":hover")) el.innerHTML = x ? dlProgress(x) : "";
      if (!x && el) el.closest(".clooking").firstElementChild.textContent = "Looking inside it…";
    } catch (_) { /* next time */ }
  }, 1000);
  state.cleanup.push(() => clearInterval(watch));
  const looked = cs.src;
  try {
    const f = await api("/blueprints/inspect", { method: "POST", body: cs.src.startsWith("/") ? { file: cs.src } : { url: cs.src } });
    if (f.cancelled) throw Object.assign(new Error("cancelled"), { quiet: true });
    // The box says something else now (cleared, or another image): this answer is about the old one.
    const now = document.getElementById("c-src")?.value.trim();
    if (addState.custom !== cs || (now !== undefined && now !== looked)) throw Object.assign(new Error("stale"), { quiet: true });
    Object.assign(cs, { found: f, family: f.family, closest: f.closest, system: { ...f.system }, name: cs.name || f.name,
      description: cs.description || f.description });
    if (f.family === "other") addState.baseOpen = true;
  } catch (e) { if (!e.quiet) toast(e.message, true); }
  clearInterval(watch);
  cs.busy = false;
  if (addState.start !== "image") return;
  // What's in the address box now wins (typed over or cleared while it looked); the other
  // fields keep what Look inside filled in.
  const now = document.getElementById("c-src")?.value.trim();
  if (addState.custom === cs && now !== undefined && now !== cs.src) {
    cs.src = now;
    if (cs.found && now !== foundSrc(cs.found)) customForget(cs);
  }
  customRender();
}

// The custom image's blueprint, created when its machine is added; its name.
async function customCreate() {
  const cs = customRead();
  if (!cs.src) { toast("give the image's address or path", true); return null; }
  if (!cs.name) { toast("name its blueprint", true); return null; }
  const NAME = /^[a-z0-9][a-z0-9.-]{0,47}$/;
  if (!NAME.test(cs.name)) { toast(`the blueprint's name: lowercase letters, digits, '.' and '-', up to 48 characters (it has ${cs.name.length})`, true); return null; }
  const mname = document.getElementById("f-name")?.value.trim() || "";
  if (!NAME.test(mname)) { toast(`the machine's name: lowercase letters, digits, '.' and '-', up to 48 characters (it has ${mname.length})`, true); return null; }
  const source = cs.found?.source || (cs.src.startsWith("/") ? { file: cs.src } : { url: cs.src });
  const auto = cs.access === "cloud-init";
  const isIso = cs.found ? !!cs.found.iso : /\.iso$/i.test(cs.src);
  const kind = isIso ? "iso" : cs.found?.source_kind || (/\.(vdi|vmdk|vhdx?|ova|raw|xz|gz|zst|bz2)$/i.test(cs.src) ? "disk" : "cloud-image");
  const system = { ...(auto ? { family: cs.family, ...(cs.family === "other" ? cs.system : {}) } : {}),
    ...(cs.found?.firmware && cs.found.firmware !== "uefi" ? { firmware: cs.found.firmware } : {}) };
  try {
    const r = await api("/blueprints/custom", { method: "POST", body: { name: cs.name, description: cs.description, source, system,
      source_kind: kind === "cloud-image" && !auto ? "disk" : kind, access: cs.access, closest: auto && cs.family !== "other" ? cs.closest : "" } });
    cs.created = !r.reused;              // made now: removed again if the machine can't be added
    return cs.name;
  } catch (e) { toast(e.message, true); return null; }
}

// Saves the changes as the user's blueprint (a layer on the one chosen); its name.
async function addSave(ask = true) {
  const st = addState;
  let name = `${st.name}-mine`;
  if (ask) {
    const f = await dialog("Save as my blueprint", `${field("Name", `<input name="n" class="text" value="${esc(name)}" pattern="[a-z0-9][a-z0-9.\\-]{0,47}" autocomplete="off">`)}
      <p class="muted" style="margin:0">A layer on ${esc(st.name)}: only the changes; everything else follows ${esc(st.name)}. In <code>~/.config/wjtest/blueprints/</code>.</p>`, { submit: "Save" });
    if (!f) return null;
    name = f.n.trim();
  }
  const layer = JSON.parse(JSON.stringify(st.layer));
  try {
    await api(`/blueprints/${encodeURIComponent(name)}`, { method: "PUT", body: { manifest: layer, files: st.files } });
    toast(`blueprint ${name} saved`);
    return name;
  } catch (e) { toast(e.message, true); return null; }
}

// An ISO: its blueprint (made, or one of that name from the same ISO used again) and the
// machine, a blank disk booting it; with start, built and its kept VM's screen opened.
async function isoAdd(start) {
  const st = addState, cs = customRead(), v = (id) => document.getElementById(id).value.trim();
  const NAME = /^[a-z0-9][a-z0-9.-]{0,47}$/;
  if (!NAME.test(cs.name)) { toast("the blueprint's name (Image): lowercase letters, digits, '.' and '-', up to 48 characters", true); return; }
  const body = { name: v("f-name"), blueprint: cs.name, description: cs.description, source: cs.found.source,
    memory: v("f-memory"), disk: v("f-disk"), cpus: v("f-cpus"), firmware: cs.firmware || "auto",
    hardware: "compatible", ...hwChoice(), build: start };
  addTyped();
  const isoAlias = addEs.alias.trim().toLowerCase();
  let r;
  try { r = await api("/machines/from-iso", { method: "POST", body }); } catch (e) { toast(e.message, true); return; }
  if (isoAlias) await api(`/machines/${encodeURIComponent(r.name)}`, { method: "PATCH", body: { aliases: [isoAlias] } }).catch((e) => toast(e.message, true));
  Object.assign(st, { custom: null, start: null, named: false, hardware: null, hwBase: null, hwParts: null, look: null, byHand: false });
  toast(`${r.name} added${r.reused ? ` (from the blueprint ${r.blueprint})` : ""}`);
  if (r.job) await startWhenBuilt(r.name, r.job, body.memory);
  else location.hash = link("");
}

// A machine from an ISO once its disk is made: a kept VM of it (its default: the machine's bare
// name means it), its screen opened (unless the user has gone elsewhere meanwhile).
async function startWhenBuilt(name, job, memory) {
  const jobPage = link(`job/${job.id}`);
  location.hash = jobPage;
  const j = await waitJob(job.id);
  if (j.state !== "done") { toast(`${name}: the build ${j.state}`, true); return; }
  const mem = /^(\d+)([MG])?$/i.exec(memory || "");
  try {
    const l = await api(`/instances/${encodeURIComponent(name)}`, { method: "POST",
      body: { on: "base", name: "default", life: "kept", display: "headless",
        ...(mem ? { memory_mb: Number(mem[1]) * ((mem[2] || "G").toUpperCase() === "G" ? 1024 : 1) } : {}) } });
    if (location.hash === jobPage) location.hash = link(`running/vm/${name}/default`);
    else toast(`${l.ref}: ${l.state}`);
  } catch (e) { toast(`${name} is ready, but its VM didn't start: ${e.message}`, true); }
}

// The guest's CPU: the arches its blueprint has images for, this machine's
// own first; one it would run emulated is marked so (correct, but many times slower).
const ARCH_LABEL = { x86_64: "x86_64", aarch64: "arm64" };
function archField(st) {
  const src = st.bp?.manifest?.source || {};
  // macOS: Apple silicon's Virtualization.framework only, whatever its source looks like.
  const arches = st.bp?.manifest?.system?.os === "macos" ? ["aarch64"]
    : [...(src.url || src.index || src.file ? ["x86_64"] : []), ...(src.aarch64 ? ["aarch64"] : [])];
  if (!arches.length) return "";
  const native = st.info?.arches || [];
  const host = st.info?.host_arch;
  const pick = arches.includes(host) ? host : arches[0];
  const label = (a) => `${ARCH_LABEL[a] || a}${native.length && !native.includes(a) ? " (emulated, slow)" : ""}`;
  if (arches.length === 1) {
    return native.length && !native.includes(pick)
      ? afld("CPU", `<span class="muted">${esc(label(pick))}</span>`, "this machine runs it emulated: correct, but many times slower") : "";
  }
  return afld("CPU", `<select id="f-arch">${arches.map((a) => `<option value="${a}"${a === pick ? " selected" : ""}>${esc(label(a))}</option>`).join("")}</select>`,
    "the blueprint has images for both");
}

export async function addMachine(build) {
  const st = addState;
  if (st.start === "image" && st.custom?.found?.iso) { await isoAdd(build); return; }
  const v = (id) => document.getElementById(id).value.trim();
  let from = st.name;
  let desktop = st.desktop;
  let made = false, chosen;
  addTyped();
  try { chosen = await acEnvSave(document.getElementById("ac-env") ? addEs : { ...addEs, env: "" }); } catch (e) { toast(e.message, true); return; }
  if (st.start === "image") {
    from = await customCreate();
    if (!from) return;
    desktop = addState.custom.desktop;
    made = addState.custom.created;
  } else if (addChanged()) {
    const saved = await addSave(true);
    if (!saved) return;
    from = saved;
  }
  try {
    const look = desktop === "console" ? {} : appearanceValues($main, "nl");
    const byHandMac = !!document.getElementById("f-byhand")?.checked;
    const { env, alias } = chosen;
    const r = await api("/machines", { method: "POST", body: { from, desktop, name: v("f-name"), memory: v("f-memory"), disk: v("f-disk"),
      cpus: v("f-cpus"), arch: document.getElementById("f-arch")?.value || undefined, ...hwChoice(), ...look,
      ...(byHandMac ? { by_hand: true } : {}), ...(alias ? { alias } : {}), ...(env && document.getElementById("ac-env") ? { env } : {}), build } });
    toast(`${r.name} added${r.job ? `; building (${r.job.id})` : ""}${(r.same_as || []).length ? `. ${r.same_as.join(", ")} ${r.same_as.length === 1 ? "is" : "are"} built from that already: a second is only useful with other hardware` : ""}`);
    const image = st.start === "image";
    const byHand = (image && st.custom?.access === "bootstrap") || (!image && st.bp?.kind === "bootstrap") || byHandMac;
    // A second machine from an ISO's blueprint: started once its disk is made, as the first was.
    const live = !image && st.bp?.kind === "plain" && st.bp.manifest.source?.kind === "iso";
    Object.assign(st, { custom: null, start: null, named: false, hardware: null, hwBase: null, hwParts: null, look: null, byHand: false });
    if (live && r.job) { await startWhenBuilt(r.name, r.job, v("f-memory")); return; }
    // Installed by hand: its screen, once its install VM is up (the build downloads the ISO first).
    location.hash = r.job && byHand ? link(`install/${encodeURIComponent(r.name)}`) : r.job ? link(`job/${r.job.id}`) : link("");
  } catch (e) {
    toast(e.message, true);
    // Not half done: the blueprint made a moment ago for it goes again (a retry makes it anew).
    if (made) { try { await api(`DELETE /blueprints/${encodeURIComponent(from)}`); } catch (_) { /* kept: reused next time */ } }
  }
}
