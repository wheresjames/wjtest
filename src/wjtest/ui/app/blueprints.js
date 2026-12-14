// wjtest's web UI: Blueprints. (ui/app.js loads the modules.)
import { $main, API, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, guardBtn, help, holdBtn, left, onNode, pageHead, whereSel } from "./screentools.js";
import { kindTag, menuSep } from "./views.js";
import { menu } from "./hardware.js";
import { bpOsIco, sico } from "./machines.js";
import { addState } from "./addmachine.js";
import { loadScript } from "./activity.js";
import { dialog, field } from "./workbench.js";

// ---- blueprints: what machines and container targets are made from --
export const bpLink = (n) => link(`blueprint/${encodeURIComponent(n)}`);
const verBadge = (v) => {
  if (!v) return "";
  const claimed = v.claimed?.date ? ` <span class="muted" title="What its author's [verified] says">· author: ${esc(v.claimed.date)}</span>` : "";
  if (v.state === "here") return `<span title="${esc(Object.entries(v.desktops || {}).map(([d, x]) => `${d}: ${x.result}`).join(", "))}">${badge(`verified ${v.date}`, v.passed?.length ? "ok" : "warn")}</span>`;
  if (v.state === "older-wjtest") return badge(`verified with wjtest ${v.wjtest}`, "warn") + claimed;
  if (v.state === "changed") return badge("changed since verified", "warn") + claimed;
  // Never verified here: nothing to say (its author's claim, if any).
  return v.claimed?.date ? `<span class="muted" title="What its author's [verified] says">author verified ${esc(v.claimed.date)}</span>` : "";
};
const bpOrigin = (b) => (b.builtin ? "built in" : b.origin?.from ? `imported` : b.extends ? "custom, a layer" : "custom");

// The page: a sidebar of blueprints (Custom, VMs and Docker tabs) beside the one chosen, its
// files, changes, preview and values. Narrow: the sidebar is the page, and the one chosen slides
// in over it (← Blueprints takes it away). The sidebar stays as it is (its tab, its scroll)
// while blueprints are opened from it.
const BP_SIDE = [["custom", "Custom"], ["vms", "VMs"], ["docker", "Docker"]];
const bpSideOf = (b) => (b.has_errors || !b.builtin ? "custom" : b.kind === "container" ? "docker" : "vms");
export const bpNarrow = () => matchMedia("(max-width: 900px)").matches;
function bpVerShort(v) {
  if (v?.state === "here") return badge("verified", v.passed?.length ? "ok" : "warn");
  if (v?.state === "older-wjtest" || v?.state === "changed") return badge(v.state === "changed" ? "changed since verified" : "verified, older wjtest", "warn");
  return "";
}
function bpTabsHtml(list) {
  return BP_SIDE.map(([k, l]) => {
    const n = list.filter((b) => bpSideOf(b) === k).length;
    return `<button role="tab" class="${k === bpState.side ? "on" : ""}" data-bpside="${k}" aria-selected="${k === bpState.side}">${sico(k)}${l} <span class="bpn">${n}</span></button>`;
  }).join("");
}
function bpItemsHtml(list, name) {
  const tab = bpState.side;
  const items = list.filter((b) => bpSideOf(b) === tab);
  // Custom: machines' first, then containers' (each marked).
  if (tab === "custom") items.sort((a, b) => (a.kind === "container") - (b.kind === "container"));
  const item = (b) => `<a class="bpitem${b.name === name ? " on" : ""}" href="${bpLink(b.name)}">
      <div class="bpitemhead">${bpOsIco(b)}<span class="mono">${esc(b.name)}</span>${b.version ? `<span class="muted">v${esc(b.version)}</span>` : ""}
        <span class="spacer"></span>${b.has_errors ? badge("broken", "bad") : b.abstract ? `<span class="bpfam" title="What its versions extend: not a machine of its own">family</span>` : tab === "custom" ? (b.kind === "container" ? kindTag("layer", "docker") : kindTag("base", "machine")) : ""}</div>
      <div class="muted bpdesc">${esc(b.has_errors ? b.error : b.description || "")}</div>
      ${b.has_errors ? "" : `<div class="bpitemmeta">${tab === "custom" ? `<span class="muted">${esc(bpOrigin(b))}${b.extends ? ` on ${esc(b.extends)}` : ""}</span>` : ""}
        ${b.used_by.length ? `<span class="muted" title="${esc(b.used_by.join(", "))}">used by ${esc(b.used_by.length > 2 ? `${b.used_by.slice(0, 2).join(", ")} +${b.used_by.length - 2}` : b.used_by.join(", "))}</span>` : ""}
        ${bpVerShort(b.verification)}</div>`}</a>`;
  // Built-ins: the usual ones, then the extras (less common needs) under More.
  const more = tab === "custom" ? [] : items.filter((b) => b.extra);
  const main = items.filter((b) => !more.includes(b));
  return main.map(item).join("") + (more.length ? `<div class="bpmore">More</div>${more.map(item).join("")}` : "") || (tab === "custom"
    ? `<div class="muted bpnone">None yet. Make a layer on a built-in one, import one, or add a machine from a custom image.
        <div class="row" style="margin-top:10px">${btn("Import…", { href: link("blueprint-import") })}${btn("Add a machine", { href: link("add") })}</div></div>`
    : '<div class="muted bpnone">None.</div>');
}
// The sidebar's width (dragged, kept), within what leaves the right side room.
const BP_SIDE_W = 300;
function bpSideWidth(shell, w) {
  const max = Math.max(220, Math.min(560, shell.clientWidth * 0.5));
  return Math.round(Math.max(220, Math.min(max, w)));
}
export function bpResizer(shell) {
  const bar = shell.querySelector(".bpresize");
  let saved = BP_SIDE_W;
  try { saved = Number(localStorage.getItem("wjtest.bpSideW")) || BP_SIDE_W; } catch (_) { /* private mode */ }
  const set = (w, keep) => {
    const v = bpSideWidth(shell, w);
    shell.style.setProperty("--bpside", `${v}px`);
    bar.setAttribute("aria-valuenow", String(v));
    if (keep) { try { localStorage.setItem("wjtest.bpSideW", String(v)); } catch (_) { /* private mode */ } bpState.cm?.refresh(); }
  };
  set(saved, false);
  bar.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    bar.setPointerCapture(ev.pointerId);
    shell.classList.add("resizing");
    const left = shell.getBoundingClientRect().left;
    const move = (e) => set(e.clientX - left, false);
    const up = (e) => {
      bar.removeEventListener("pointermove", move);
      bar.removeEventListener("pointerup", up);
      bar.removeEventListener("pointercancel", up);
      shell.classList.remove("resizing");
      set(e.clientX - left, true);
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", up);
    bar.addEventListener("pointercancel", up);
  });
  bar.addEventListener("dblclick", () => set(BP_SIDE_W, true));
  bar.addEventListener("keydown", (ev) => {
    const d = { ArrowLeft: -16, ArrowRight: 16 }[ev.key];
    if (!d) return;
    ev.preventDefault();
    set(shell.querySelector(".bpside").offsetWidth + d, true);
  });
}
// The page's frame, kept when it's already there; returns the right side to fill.
function bpLayout(list, name) {
  let shell = $main.querySelector(":scope > .bpshell");
  const fresh = !shell || shell.dataset.where !== state.where;
  if (fresh) {
    $main.innerHTML = `<div class="bpshell" data-where="${esc(state.where)}">
      <aside class="bpside">
        <div class="bpbar"><h1>Blueprints${help("What machines and container images are made from: custom ones, and the ones built into wjtest.")}</h1>
          <span class="spacer"></span>${btn("New…", { href: link("newblueprint"), title: "A new Docker blueprint: an image, and a desktop if wanted" })}${btn("Import…", { href: link("blueprint-import") })}</div>
        ${(state.nodes || []).length ? `<div class="bpwhere"><span>Computer</span>${whereSel("blueprints")}</div>` : ""}
        <div class="bpsidetabs" role="tablist"></div>
        <div class="bpitems"></div>
      </aside>
      <div class="bpresize" role="separator" aria-orientation="vertical" aria-label="sidebar width" tabindex="0" title="Drag to resize (double-click: as it was)"></div>
      <section class="bpdetail"></section></div>`;
    shell = $main.querySelector(".bpshell");
    bpResizer(shell);
    shell.addEventListener("click", (ev) => {
      const t = ev.target.closest("[data-bpside]");
      if (!t) return;
      bpState.side = t.dataset.bpside;
      try { localStorage.setItem("wjtest.bpSide", bpState.side); } catch (_) { /* private mode */ }
      shell.querySelector(".bpsidetabs").innerHTML = bpTabsHtml(bpState.list);
      const items = shell.querySelector(".bpitems");
      items.innerHTML = bpItemsHtml(bpState.list, shell.dataset.name || "");
      items.scrollTop = 0;
    });
  }
  // Opening one shows its tab; browsing another tab meanwhile isn't undone by its pages.
  const chosen = name && list.find((b) => b.name === name);
  if (chosen && (fresh || shell.dataset.name !== name)) bpState.side = bpSideOf(chosen);
  if (!BP_SIDE.some(([k]) => k === bpState.side)) bpState.side = list.some((b) => bpSideOf(b) === "custom") ? "custom" : "vms";
  bpState.list = list;
  shell.querySelector(".bpsidetabs").innerHTML = bpTabsHtml(list);
  const items = shell.querySelector(".bpitems");
  items.innerHTML = bpItemsHtml(list, name || "");
  if (chosen && fresh) items.querySelector(".bpitem.on")?.scrollIntoView({ block: "nearest" });
  shell.dataset.name = name || "";
  const pane = shell.querySelector(".bpdetail");
  const was = shell.classList.contains("picked");
  if (name && !was) {
    // Slides in (narrow), from where it is: not on a page opened as it is (a link, a reload).
    if (fresh) shell.classList.add("instant");
    void pane.offsetWidth;
    shell.classList.add("picked");
    if (fresh) requestAnimationFrame(() => requestAnimationFrame(() => shell.classList.remove("instant")));
  } else if (!name) shell.classList.remove("picked");
  document.body.classList.add("bpwide");
  document.body.classList.toggle("bpopen", !!name);
  // Leaving the page takes them away; going to another of its views keeps them, so the layout
  // doesn't jump while that one loads.
  if (!bpState.leaving) {
    bpState.leaving = true;
    state.cleanup.push(() => {
      bpState.leaving = false;
      if (!/^#\/(@[^/]+\/)?blueprints?(\/|\?|$)/.test(location.hash)) document.body.classList.remove("bpwide", "bpopen");
    });
  }
  return { pane, slidingOut: !name && was && bpNarrow() };
}
const bpBack = () => `<a class="bpback" href="${link("blueprints")}" title="All blueprints" aria-label="All blueprints">←</a>`;
// The right side's top bar, level with the sidebar's: the name, what it is, its actions.
const bpHead = (title, small, acts = "") => `<div class="bpbar">${bpBack()}<h1>${title}${small ? ` <small>${small}</small>` : ""}</h1>
  <span class="spacer"></span><div class="acts">${acts}</div></div>`;

export async function viewBlueprints() {
  const list = await api("/blueprints");
  const { pane, slidingOut } = bpLayout(list, "");
  const fill = () => {
    if ($main.querySelector(".bpshell.picked")) return;
    pane.innerHTML = `${bpHead('<span class="muted" style="font-weight:400">No blueprint open</span>', "")}<div class="bpintro"><div class="bpintrobox">
      <h2>Pick a blueprint</h2>
      <p>Its files, what changed in it, what a build of it gets and its values. Custom ones can be edited here.</p>
      <p class="muted">Custom ones are user-defined: a layer on a built-in one or a copy, imported, or made from a custom image.
        The built-in ones are wjtest's own, for VMs and for Docker.</p>
      <div class="row" style="justify-content:center">${btn("New Docker blueprint…", { href: link("newblueprint") })}${btn("Import…", { href: link("blueprint-import") })}${btn("Add a machine", { href: link("add") })}</div></div></div>`;
  };
  // Narrow: what was open slides away first, as it was.
  if (slidingOut) setTimeout(fill, 300); else fill();
  $main.onclick = bpClick;
  state.cleanup.push(() => { $main.onclick = null; });
}

async function bpClick(ev) {
  const b = ev.target.closest("button");
  if (!b || b.closest("dialog")) return;
  const d = b.dataset;
  if (d.bplayer || d.bpcopy) {
    const from = d.bplayer || d.bpcopy;
    const f = await dialog(d.bplayer ? `A layer on ${from}` : `Copy ${from}`, `${field("Name", `<input name="n" class="text" value="${esc(from)}-custom" pattern="[a-z0-9][a-z0-9.\\-]{0,47}" required autocomplete="off">`)}
      <p class="muted" style="margin:0">${d.bplayer ? `Only the changes are stored in it; everything else follows ${esc(from)}, including its updates.` : `All of ${esc(from)}'s values and files, as a custom blueprint: ${esc(from)}'s later changes don't reach it.`}</p>`, { submit: d.bplayer ? "Make the layer" : "Copy" });
    if (!f) return;
    try {
      await api(`/blueprints/${encodeURIComponent(from)}/copy`, { method: "POST", body: { to: f.n.trim(), layer: !!d.bplayer } });
      location.hash = bpLink(f.n.trim());
    } catch (e) { toast(e.message, true); }
    return;
  }
  if (d.bpverify) {
    const desks = (d.desktops || "").split(" ").filter(Boolean);
    const f = await dialog(`Verify ${d.bpverify}`, `<p class="muted" style="margin:0">${d.kind === "container"
        ? `Builds ${esc(d.bpverify)}'s images, then runs wjtest's guest checks in a session of it.`
        : "Builds a throwaway machine from it, runs wjtest's guest checks on it, and throws it away. A machine build takes 20–60 minutes."}
      The result is kept on this node.</p>
      ${d.kind !== "container" && desks.length > 1 ? field("Desktop", `<select name="desktop"><option value="">each of them (${desks.length} builds)</option>${desks.map((x) => `<option>${esc(x)}</option>`).join("")}</select>`) : ""}`, { submit: "Verify" });
    if (!f) return;
    try {
      const job = await api(`/blueprints/${encodeURIComponent(d.bpverify)}/verify`, { method: "POST", body: { desktop: f.desktop || "" } });
      location.hash = link(`job/${job.id}`);
    } catch (e) { toast(e.message, true); }
    return;
  }
  if (d.bpupdates) {
    try {
      const r = await api(`/blueprints/${encodeURIComponent(d.bpupdates)}/updates`, { method: "POST" });
      if (!r.changed) { toast(`${d.bpupdates}: no change at its origin (version ${r.version || "-"})`); return; }
      importState.data = r;
      importState.update = d.bpupdates;
      location.hash = link(`blueprint-import/${r.id}`);
    } catch (e) { toast(e.message, true); }
  }
}

// A line diff (LCS) of two texts: [[" "|"-"|"+", line], ...].
function lineDiff(a, b) {
  const A = a.split("\n"), B = b.split("\n"), n = A.length, m = B.length;
  if (n * m > 4e6) return [...A.map((x) => ["-", x]), ...B.map((x) => ["+", x])];
  const W = m + 1, L = new Uint32Array((n + 1) * W);
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i * W + j] = A[i] === B[j] ? L[(i + 1) * W + j + 1] + 1 : Math.max(L[(i + 1) * W + j], L[i * W + j + 1]);
  const out = [];
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (A[i] === B[j]) { out.push([" ", A[i]]); i++; j++; } else if (L[(i + 1) * W + j] >= L[i * W + j + 1]) out.push(["-", A[i++]]); else out.push(["+", B[j++]]);
  }
  while (i < n) out.push(["-", A[i++]]);
  while (j < m) out.push(["+", B[j++]]);
  return out;
}
// Shown with 3 lines of context around each change.
function diffHtml(a, b) {
  const d = lineDiff(a ?? "", b ?? "");
  if (!d.some(([t]) => t !== " ")) return '<div class="muted">the same</div>';
  const keep = d.map(([t], k) => t !== " " || d.slice(Math.max(0, k - 3), k + 4).some(([u]) => u !== " "));
  let html = "", gap = false;
  d.forEach(([t, s], k) => {
    if (!keep[k]) { if (!gap) html += '<div class="dgap">⋯</div>'; gap = true; return; }
    gap = false;
    html += `<div class="d${t === "+" ? "add" : t === "-" ? "del" : "ctx"}">${t === " " ? "&nbsp;" : t} ${esc(s)}</div>`;
  });
  return `<pre class="diff">${html}</pre>`;
}

let cmLoading = null;
export function codeMirror() {
  // Its stylesheet as well as its scripts: an editor drawn before its CSS arrives flashes unstyled.
  cmLoading ??= (async () => {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = "/ui/vendor/codemirror/codemirror.css";
    const cssDone = new Promise((ok) => { css.onload = ok; css.onerror = ok; });
    document.head.appendChild(css);
    await loadScript("/ui/vendor/codemirror/codemirror.js");
    await loadScript("/ui/vendor/codemirror/modes.js");
    await loadScript("/ui/vendor/codemirror/modes-more.js");
    await cssDone;
    return window.CodeMirror;
  })();
  cmLoading.catch(() => document.body.classList.add("cmfail"));
  return cmLoading;
}
// Ready (scripts, modes and stylesheet): the editors can replace their fields at once.
export let cmReady = null;
// A file's highlighting by its name (vendor/codemirror: modes.js, modes-more.js); null: plain.
const CM_MODES = [
  [/\.toml$/i, "toml"], [/\.ya?ml$/i, "yaml"], [/(^|\/)Dockerfile$|\.dockerfile$/i, "dockerfile"],
  [/\.(sh|bash|env)$|^desktops\/|(^|\/)wjtest-base$/i, "shell"],
  [/\.(xml|xsd|xsl|xslt|xaml|plist|svg|wxs|manifest|html?)$/i, "xml"],
  [/\.(ps1|psm1|psd1)$/i, "powershell"], [/\.py$/i, "python"],
  [/\.(json|jsonc)$|(^|\/)wjtest-blueprint$/i, "application/json"], [/\.(js|mjs|cjs)$/i, "javascript"],
  [/\.css$/i, "css"], [/\.(md|markdown)$/i, "markdown"], [/\.(diff|patch)$/i, "diff"],
  [/\.(conf|cfg|ini|properties|service|socket|timer|desktop|reg|inf)$/i, "properties"],
];
export const cmMode = (rel) => CM_MODES.find(([re]) => re.test(rel))?.[1] || null;

// A blueprint's page: its files (edited in place when it's the user's), what changed (against
// what it extends, or a previous save), what a build gets (preview), its values resolved.
const bpState = { name: "", texts: null, edits: {}, cur: "blueprint.toml", cm: null, list: [],
  side: (() => { try { return localStorage.getItem("wjtest.bpSide") || ""; } catch (_) { return ""; } })() };
export async function viewBlueprint(name, tab) {
  tab = String(tab || "files").split("?")[0];        // Preview's ?desktop= is for it to read, not part of the tab
  const list = await api("/blueprints");
  const entry = list.find((b) => b.name === name);
  let bp, tx;
  try {
    if (entry?.has_errors) throw new Error("broken");
    [bp, tx] = await Promise.all([api(`/blueprints/${encodeURIComponent(name)}`), api(`/blueprints/${encodeURIComponent(name)}/texts`)]);
  } catch (e) {
    if (!entry?.has_errors && !/no blueprint/.test(e.message)) throw e;
    const { pane } = bpLayout(list, name);
    $main.onclick = bpClick;
    state.cleanup.push(() => { $main.onclick = null; });
    // Broken (its files don't load): why, and Delete. Gone (deleted here, from the command
    // line or on disk): said so.
    pane.innerHTML = entry?.has_errors
      ? `${bpHead(esc(name), "custom", holdBtn("Delete", { act: `DELETE /blueprints/${name}`, label: `delete blueprint ${name}`,
          after: link("blueprints"), confirm: `Delete the blueprint ${name}? Its files go (${entry.dir}).` }))}
        <div class="bpbody">${badge("broken", "bad")} <span class="muted">${esc(entry.error)}</span></div>`
      : `${bpHead(esc(name), "")}<div class="bpbody"><div class="empty">There's no blueprint ${esc(name)} (any more).</div></div>`;
    return;
  }
  if (bpState.name !== name) Object.assign(bpState, { name, edits: {}, cur: "blueprint.toml", ps: null });
  bpState.tab = tab;
  bpState.texts = tx.texts;
  const own = !bp.builtin;
  const files = { ...tx.texts };
  for (const [rel, v] of Object.entries(bpState.edits)) { if (v === null) delete files[rel]; else files[rel] = v; }
  const inherited = (bp.files || []).filter((rel) => !(rel in files) && bp.file_owner[rel] !== name);
  const wjFiles = bp.wjtest_files || [];
  const WJ = "wjtest:";
  if (!(bpState.cur in files) && !inherited.includes(bpState.cur)
      && !(bpState.cur.startsWith(WJ) && wjFiles.some((f) => WJ + f.rel === bpState.cur))) bpState.cur = "blueprint.toml";
  const dirty = Object.keys(bpState.edits).length > 0;
  const tabs = [["files", "Files"], ["changes", "Changes"], ...(bp.abstract ? [] : [["preview", "Preview"]]), ["values", "Values"]];
  if (tab === "tools" && bp.kind !== "container") tab = "files";
  const kindTxt = bp.kind === "container" ? "a container target" : "machines";
  // What the tab shows, fetched before anything on the page changes: the page is redrawn at
  // once, not emptied first and filled as each part arrives (which flickers).
  const pre = {};
  if (tab === "files") {
    [pre.text, pre.CM] = await Promise.all([
      bpState.cur in files ? files[bpState.cur]
        : bpState.cur.startsWith(WJ) ? api(`/wjtest-files/${bpState.cur.slice(WJ.length)}`)
        : api(`/blueprints/${encodeURIComponent(name)}/files/${bpState.cur}`),
      codeMirror().catch(() => null)]);
  } else if (tab === "changes" && !tx.parent && tx.history.length) {
    pre.snap = { [tx.history[0]]: (await api(`/blueprints/${encodeURIComponent(name)}/texts?snap=${encodeURIComponent(tx.history[0])}`)).texts };
  } else if (tab === "preview" && bp.kind === "container" && bpState.edits["blueprint.toml"] !== undefined) {
    // With unsaved edits to its values (Files'): as they'd build.
    pre.edited = await api("/blueprints/preview", { method: "POST", body: { name, text: bpState.edits["blueprint.toml"] } })
      .then((r) => r.dockerfile).catch((e) => `# not valid as edited: ${e.message}`);
  } else if (tab === "preview" && bp.kind !== "container" && !bp.abstract) {
    const desk = new URLSearchParams(location.hash.split("?")[1] || "").get("desktop") || (bp.desktops || [])[0] || "";
    pre.pv = desk ? (await api(`/blueprints/${encodeURIComponent(name)}?desktop=${encodeURIComponent(desk)}`)).preview : bp.preview;
  }
  const { pane } = bpLayout(list, name);
  const acts = `${bp.builtin ? btn("Make a layer…", { bplayer: name }, "primary") : ""}${bp.kind === "container" && !bp.used_by.length ? btn("Build it", { bpbuild: name }) : ""}${bp.kind !== "container" && !bp.abstract ? btn("Add a machine from it", { bpmachine: name }) : ""}${menu([
    btn("Copy…", { bpcopy: name }), `<a class="btnlike" href="${API + state.base}/blueprints/${encodeURIComponent(name)}/export" download>Export</a>`,
    name.startsWith("windows") || bp.abstract ? "" : btn("Verify…", { bpverify: name, desktops: (bp.desktops || []).join(" "), kind: bp.kind }),
    bp.origin?.from && !bp.origin.from.startsWith("upload:") ? btn("Check for updates", { bpupdates: name }) : "",
    own ? menuSep : "", own ? holdBtn("Delete", { act: `DELETE /blueprints/${name}`, label: `delete blueprint ${name}`, after: link("blueprints"),
      confirm: `Delete the blueprint ${name}? Its files go (${bp.dir}).` }) : ""])}`;
  pane.innerHTML = `${bpHead(esc(name), `${esc(bpOrigin(bp))}${bp.version ? ` · v${esc(bp.version)}` : ""}`, acts)}
    <div class="bpinfo">${esc(bp.description || "")} <span class="muted">· ${bp.abstract ? "a family: what its versions extend, not a machine of its own" : `for ${kindTxt}`}${bp.extends ? ` · a layer on <a href="${bpLink(bp.extends)}">${esc(bp.extends)}</a>` : ""}
        · used by ${bp.used_by.length ? bp.used_by.map(esc).join(", ") : "nothing yet"}</span>${verBadge(bp.verification) ? ` · ${verBadge(bp.verification)}` : ""}
      ${bp.origin?.from ? `<div class="muted">imported from <span class="mono">${esc(bp.origin.from)}</span> on ${esc(bp.origin.date || "")}${bp.origin.version ? `, version ${esc(bp.origin.version)}` : ""}</div>` : ""}
      ${(bp.preview?.unmet || []).map((u) => `<div>${badge("needs", "warn")} ${esc(u)}</div>`).join("")}</div>
    <div class="bptabs">${tabs.map(([k, l]) => `<a href="${link(`blueprint/${encodeURIComponent(name)}/${k}`)}" class="${k === tab ? "on" : ""}">${l}</a>`).join("")}</div>
    <div class="bpbody${tab === "files" ? " fill" : ""}" id="bpbody"></div>`;
  const body = document.getElementById("bpbody");
  $main.onclick = (ev) => bpPageClick(ev, bp, tx);
  state.cleanup.push(() => { $main.onclick = null; bpState.cm = null; });
  if (tab === "files") {
    // A file: its folder dimmed, its name plain, cut short with an ellipsis (the whole path in its title).
    const fileBtn = (rel, title) => {
      const path = rel.startsWith(WJ) ? rel.slice(WJ.length) : rel, cut = path.lastIndexOf("/") + 1;
      return `<button class="bpfile${rel === bpState.cur ? " on" : ""}" data-bpfile="${esc(rel)}" title="${esc(title ? `${path}: ${title}` : path)}">
        <span class="bpfname mono">${cut ? `<span class="bpfdir">${esc(path.slice(0, cut))}</span>` : ""}${esc(path.slice(cut))}</span>${rel in bpState.edits ? badge("edited", "warn") : ""}</button>`;
    };
    const group = (label, items, note = "") => `<div class="bpgroup"><div class="bpinh">${label}${note ? `<span class="bpnote">${note}</span>` : ""}</div>${items}</div>`;
    // Inherited files by the blueprint they come from, nearest first.
    const owners = [...new Set((bp.chain || []).filter((b) => b !== name))].filter((b) => inherited.some((r) => bp.file_owner[r] === b));
    const ownList = ["blueprint.toml", ...Object.keys(files).filter((r) => r !== "blueprint.toml").sort()];
    const wjCur = bpState.cur.startsWith(WJ) ? wjFiles.find((f) => WJ + f.rel === bpState.cur) : null;
    const readOnly = !own || inherited.includes(bpState.cur) || !!wjCur;
    body.innerHTML = `<div class="bpfiles"><div class="bplist">${group("Its own", ownList.map((r) => fileBtn(r)).join(""))}
        ${owners.map((o) => group(`From <span class="mono">${esc(o)}</span>`, inherited.filter((r) => bp.file_owner[r] === o).map((r) => fileBtn(r)).join(""))).join("")}
        ${own ? `<div class="row" style="margin-top:8px">${btn("Add a file…", { bpnew: "1" })}</div>` : ""}
        ${wjFiles.length ? group("wjtest's", wjFiles.map((f) => fileBtn(WJ + f.rel, f.what)).join(""), "read-only") : ""}</div>
      <div class="bped"><div class="row bpedhead"><span class="mono">${esc(wjCur ? wjCur.rel : bpState.cur)}</span>
          ${readOnly ? `<span class="muted">${wjCur ? `wjtest's, read-only: ${esc(wjCur.what)}` : !own ? "built in: read-only (make a layer to change it)" : `${esc(bp.file_owner[bpState.cur])}'s: change it here to override it`}</span>` : ""}
          <div class="spacer"></div>${own && inherited.includes(bpState.cur) ? btn("Override it here", { bpoverride: bpState.cur }) : ""}
          ${own && !readOnly && bpState.cur !== "blueprint.toml" ? btn("Remove", { bprm: bpState.cur, title: "Removed on save" }) : ""}</div>
        <div id="bpeditor"></div>
        ${own ? `<div class="row bpfoot"><span class="bpstat">${dirty ? `${badge("unsaved", "warn")} ${guardBtn("Discard edits", { bpdiscard: "1", title: "Throws away every unsaved edit of this blueprint." })}` : '<span class="muted">Saved files are checked (values, sources, scripts in place) before they replace the old ones; the last 10 saves are kept.</span>'}</span>
          <div class="spacer"></div>${btn("Save", { bpsave: "1" }, dirty ? "primary" : "")}</div>` : ""}</div></div>`;
    const text = pre.text;
    const host = document.getElementById("bpeditor");
    try {
      const CM = pre.CM;
      if (!CM) throw new Error("no editor");
      const cm = CM(host, { value: text, mode: cmMode(bpState.cur.startsWith(WJ) ? bpState.cur.slice(WJ.length) : bpState.cur), lineNumbers: true, readOnly, indentUnit: 2, tabSize: 4, lineWrapping: false, viewportMargin: 50 });
      bpState.cm = cm;
      cm.on("change", () => {
        const v = cm.getValue();
        const was = bpState.cur in bpState.edits;
        if (v === tx.texts[bpState.cur]) delete bpState.edits[bpState.cur]; else bpState.edits[bpState.cur] = v;
        if (was !== (bpState.cur in bpState.edits)) bpMarkDirty();
      });
      state.refresh = () => {};      // the editor isn't redrawn by the node's events
    } catch (_) {
      host.innerHTML = `<textarea class="mono bpta" ${readOnly ? "readonly" : ""}>${esc(text)}</textarea>`;
      host.querySelector("textarea").addEventListener("input", (e) => { bpState.edits[bpState.cur] = e.target.value; });
    }
  } else if (tab === "changes") {
    const opts = [...(tx.parent ? [["parent", `what it extends (${tx.parent.name}): its resolved values and files`]] : []),
      ...tx.history.map((h) => [`snap:${h}`, `its save of ${h.slice(0, 4)}-${h.slice(4, 6)}-${h.slice(6, 8)} ${h.slice(9, 11)}:${h.slice(11, 13)}:${h.slice(13, 15)}`])];
    if (!opts.length) { body.innerHTML = `<div class="empty">${bp.builtin ? "Built in: wjtest's own, changed with wjtest's releases." : "Nothing to compare with yet: it extends nothing and has no earlier save."}</div>`; return; }
    body.innerHTML = `<div class="row">Compared with <select id="bpcmp">${opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("")}</select></div><div id="bpdiff"></div>`;
    const show = async () => {
      const v = document.getElementById("bpcmp").value;
      const out = document.getElementById("bpdiff");
      let pairs;
      if (v === "parent") {
        pairs = [["values (resolved)", tx.parent.manifest, tx.resolved_values],
          ...[...new Set([...Object.keys(tx.parent.files), ...Object.keys(files).filter((r) => r !== "blueprint.toml")])].sort()
            .map((r) => [r, tx.parent.files[r] ?? "", r in files ? files[r] : tx.parent.files[r] ?? ""])];
      } else {
        const snap = v.slice(5);
        const old = pre.snap?.[snap] ?? (await api(`/blueprints/${encodeURIComponent(name)}/texts?snap=${encodeURIComponent(snap)}`)).texts;
        pairs = [...new Set([...Object.keys(old), ...Object.keys(files)])].sort((a, b) => (a === "blueprint.toml" ? -1 : b === "blueprint.toml" ? 1 : a.localeCompare(b)))
          .map((r) => [r, old[r] ?? "", files[r] ?? ""]);
      }
      const changed = pairs.filter(([, a, b]) => a !== b);
      out.innerHTML = changed.length ? changed.map(([r, a, b]) => `<h3 class="dfile mono">${esc(r)}${!a ? ` ${badge("added", "ok")}` : !b ? ` ${badge("removed", "bad")}` : ""}</h3>${diffHtml(a, b)}`).join("")
        : '<div class="muted" style="margin-top:10px">No differences.</div>';
    };
    document.getElementById("bpcmp").addEventListener("change", show);
    await show();
  } else if (tab === "preview" && bp.abstract) {
    body.innerHTML = `<div class="empty">A family blueprint isn't built: its versions are. Preview one of them, or <b>Make a layer…</b> to start a new version from it.</div>`;
  } else if (tab === "preview") {
    if (bp.kind === "container") {
      const pv = bp.preview;
      body.innerHTML = `<h3 class="dfile">Its base image's Dockerfile <span class="muted">(${esc(pre.edited !== undefined ? "with unsaved edits" : pv.dockerfile_from === "generated by wjtest" ? "generated by wjtest from its values" : `its own, from ${pv.dockerfile_from}: replaces wjtest's`)})</span></h3>
        ${pv.dockerfile_problems?.length ? `<div>${badge("refused", "bad")} ${pv.dockerfile_problems.map(esc).join("; ")}</div>` : ""}
        <pre class="log" data-lang="dockerfile">${esc(pre.edited ?? pv.dockerfile)}</pre>
        <h3 class="dfile">wjtest's setup on it <span class="muted">(read-only: wjtest's session, VNC, audio, the checks' tools)</span></h3>
        <pre class="log" data-lang="dockerfile">${esc(pv.setup_dockerfile)}</pre><div class="muted">Its context: ${pv.setup_files.filter((r) => !r.startsWith("docker/common/") && !r.startsWith("gnome/")).map((r) => `<code>${esc(r)}</code>`).join(", ")} and wjtest's <code>docker/common/</code>, <code>gnome/</code>.</div>`;
      return;
    }
    const desks = bp.desktops || [];
    const desk = new URLSearchParams(location.hash.split("?")[1] || "").get("desktop") || desks[0] || "";
    const pv = pre.pv;
    if (!pv) { body.innerHTML = '<div class="muted">No preview.</div>'; return; }
    body.innerHTML = `${desks.length ? `<div class="row">Desktop <select id="bpdesk">${desks.map((x) => `<option${x === desk ? " selected" : ""}>${esc(x)}</option>`).join("")}</select></div>` : ""}
      <h3 class="dfile">Settings <span class="muted">(what the build is given: GUEST_*)</span></h3>
      <pre class="log" data-lang="shell">${esc(Object.entries(pv.settings).filter(([, v]) => v !== "").map(([k, v]) => `${k}=${v}`).join("\n"))}</pre>
      ${pv.writes ? `<h3 class="dfile">The files it writes into the machine <span class="muted">(click one to read it)</span></h3>
        <div class="udfiles">${pv.writes.map((f) => udFileHtml(f, own)).join("")}</div>
        <h3 class="dfile">user-data (cloud-init) <span class="muted">(how they get there: the first boot's instructions)</span></h3>
        <pre class="log" style="max-height:50vh" data-lang="yaml">${esc(pv.user_data_shown)}</pre>`
      : `<h3 class="dfile">What goes into the machine</h3>
        <pre class="log">${esc(pv.staged.map((x) => `${String(x.bytes).padStart(8)}  ${x.path}`).join("\n"))}</pre>
        <h3 class="dfile">The base script <span class="muted">(${esc(pv.base_script_from === "wjtest" ? "wjtest's" : `from ${pv.base_script_from}: replaces wjtest's`)})</span></h3>
        <pre class="log" style="max-height:50vh" data-lang="shell">${esc(pv.base_script)}</pre>`}`;
    document.getElementById("bpdesk")?.addEventListener("change", (e) => {
      location.hash = `${link(`blueprint/${encodeURIComponent(name)}/preview`)}?desktop=${encodeURIComponent(e.target.value)}`;
    });
  } else {
    body.innerHTML = `<p class="muted" style="margin-top:0">Its values with what it extends merged in${bp.extends ? ` (${bp.chain.map(esc).join(" ← ")})` : ""}: what a build uses.</p>
      <pre class="log" data-lang="toml">${esc(tx.resolved)}</pre>`;
  }
}

// One file the base build writes (Preview): its path, mode and size, where it comes from, and
// how to change it (its file in Files, the Values tab, or a file of its own to replace wjtest's).
function udFileHtml(f, own) {
  const lang = cmMode(f.path) || "";
  const go = f.rel ? btn(own ? "Edit" : "Open", { bpfile: f.rel, title: `${f.rel}, in the Files tab` })
    : f.tab ? btn("Values", { href: link(`blueprint/${encodeURIComponent(bpState.name)}/${f.tab}`), title: "Its values, in the Values tab (set in blueprint.toml)" })
      : f.add && own ? btn("Replace it…", { bpaddfile: f.add, title: `Adds ${f.add} to the blueprint, starting from this one: the custom copy then replaces wjtest's (rarely needed: its values and hooks cover most changes)` }) : "";
  return `<details class="udfile"><summary><span class="udpath mono">${esc(f.path)}</span>
      <span class="muted udmeta">${f.mode ? `${esc(f.mode)} · ` : ""}${f.bytes.toLocaleString()} bytes</span>
      <span class="udwhat">${esc(f.what)}</span><span class="udgo">${go}</span></summary>
    ${f.text === null ? '<div class="muted udbin">Not text.</div>' : `<pre class="log"${lang ? ` data-lang="${lang}"` : ""}>${esc(f.text)}</pre>`}</details>`;
}

// A new file of the blueprint, started from what it replaces (Add a file…; Preview's Replace it…).
async function bpAddFile(name, rel) {
  const starter = rel.endsWith(".sh") && rel !== "base.sh" ? "#!/bin/sh\n# Runs as root inside the machine (or the image build). Told the blueprint and the desktop\n# chosen (BLUEPRINT_*, GUEST_*); its files/ are beside it.\nset -eu\n\n"
    : rel === "Dockerfile" || rel === "base.sh" || rel === "user-data.yaml" ? (await api(`/blueprints/${encodeURIComponent(name)}`)).preview?.[rel === "Dockerfile" ? "dockerfile" : rel === "base.sh" ? "base_script" : "user_data"] || "" : "";
  bpState.edits[rel] = starter;
  bpState.cur = rel;
  const files = link(`blueprint/${encodeURIComponent(name)}/files`);
  if (location.hash.split("?")[0] !== files) location.hash = files; else await viewBlueprint(name, "files");
}

function bpMarkDirty() {
  const foot = $main.querySelector(".bpfoot");
  const dirty = Object.keys(bpState.edits).length > 0;
  if (foot) {
    foot.querySelector(".bpstat").innerHTML = dirty ? `${badge("unsaved", "warn")} ${guardBtn("Discard edits", { bpdiscard: "1", title: "Throws away every unsaved edit of this blueprint." })}` : '<span class="muted">No unsaved edits.</span>';
    foot.querySelector("[data-bpsave]")?.classList.toggle("primary", dirty);
  }
  $main.querySelector(`[data-bpfile="${CSS.escape(bpState.cur)}"]`)?.querySelector(".badge")?.remove();
  if (bpState.cur in bpState.edits) $main.querySelector(`[data-bpfile="${CSS.escape(bpState.cur)}"]`)?.insertAdjacentHTML("beforeend", ` ${badge("edited", "warn")}`);
}

async function bpPageClick(ev, bp, tx) {
  const b = ev.target.closest("button");
  if (!b || b.closest("dialog")) return;
  const d = b.dataset, name = bp.name;
  if (d.bplayer || d.bpcopy || d.bpverify || d.bpupdates) { await bpClick(ev); return; }
  if (d.bpfile) {
    ev.preventDefault();                  // in a summary: not its fold
    bpState.cur = d.bpfile;
    const files = link(`blueprint/${encodeURIComponent(name)}/files`);
    if (location.hash.split("?")[0] !== files) location.hash = files; else await viewBlueprint(name, "files");
    return;
  }
  if (d.bpmachine) { addState.name = name; location.hash = link("add"); return; }
  if (d.bpbuild) {
    try { const job = await api(`/containers/${encodeURIComponent(name)}/build`, { method: "POST" }); location.hash = link(`job/${job.id}`); } catch (e) { toast(e.message, true); }
    return;
  }
  if (d.bpnew) {
    const f = await dialog("Add a file", `${field("Path", `<select name="p">
        <option value="hooks/before-desktop.sh">hooks/before-desktop.sh: after the repositories, before the desktop's packages</option>
        <option value="hooks/after-base.sh">hooks/after-base.sh: at the end of the base</option>
        <option value="hooks/after-setup.sh">hooks/after-setup.sh: after wjtest's setup (the setup layer)</option>
        ${bp.kind === "container" ? '<option value="Dockerfile">Dockerfile: replaces the generated one (not recommended)</option>' : '<option value="base.sh">base.sh: replaces wjtest\'s base script (not recommended)</option><option value="user-data.yaml">user-data.yaml: replaces the generated cloud-init (rarely wanted)</option>'}
        <option value="README.md">README.md: what it is, what works</option><option value="files/">files/…: a file for the scripts (name it below)</option></select>`)}
      ${field("Name under files/", '<input name="fname" class="text" placeholder="e.g. proxy.conf" autocomplete="off">', "only for files/")}`, { submit: "Add" });
    if (!f) return;
    const rel = f.p === "files/" ? `files/${f.fname.trim()}` : f.p;
    if (rel === "files/") return;
    await bpAddFile(name, rel);
    return;
  }
  if (d.bpaddfile) { ev.preventDefault(); await bpAddFile(name, d.bpaddfile); return; }
  if (d.bpoverride) {
    bpState.edits[d.bpoverride] = await api(`/blueprints/${encodeURIComponent(name)}/files/${d.bpoverride}`);
    await viewBlueprint(name, "files");
    return;
  }
  if (d.bprm) {
    bpState.edits[d.bprm] = null;
    bpState.cur = "blueprint.toml";
    await viewBlueprint(name, "files");
    return;
  }
  if (d.bpdiscard) { bpState.edits = {}; await viewBlueprint(name, bpState.tab || "files"); return; }
  if (d.bpsave) {
    const texts = { "blueprint.toml": bpState.edits["blueprint.toml"] ?? tx.texts["blueprint.toml"] };
    for (const [rel, v] of Object.entries(bpState.edits)) if (rel !== "blueprint.toml") texts[rel] = v;
    try {
      await api(`/blueprints/${encodeURIComponent(name)}/texts`, { method: "PUT", body: { texts } });
      bpState.edits = {};
      toast(`${name} saved${bp.used_by.length ? `: ${bp.used_by.join(", ")} will show what it changed as outdated` : ""}`);
      await viewBlueprint(name, bpState.tab || "files");
    } catch (e) { toast(e.message, true); }
  }
}

// Import: a file, a URL or a git repository, staged and reviewed before it's saved.
const importState = { data: null, update: "" };
export async function viewImport(id) {
  if (!id || !importState.data || importState.data.id !== id) {
    importState.data = null;
    importState.update = "";
    $main.innerHTML = `<a class="back" href="${link("blueprints")}">← Blueprints</a>${pageHead("Import a blueprint", { small: onNode() })}
      <div class="panel addform">
        <p class="muted" style="margin-top:0">Nothing is built or run on import: every value and script is shown for review first, then saved as a custom blueprint.
          Its scripts run only inside the machines and images built from it, never on this computer.</p>
        ${field("From a URL or a git repository", '<input id="imp-src" class="text" style="width:100%" placeholder="https://…/name-1.wjbp.tar.gz   or   https://github.com/…/blueprints.git#path" autocomplete="off">')}
        ${field("Or a file", '<input id="imp-file" type="file" accept=".gz,.tgz,application/gzip">', "a .wjbp.tar.gz (wjtest blueprint export, or Export on a blueprint)")}
        <div class="row" style="margin-top:12px"><div class="spacer"></div>${btn("Review", { impgo: "1" }, "primary")}</div>
      </div>`;
    $main.onclick = async (ev) => {
      if (!ev.target.closest("[data-impgo]")) return;
      const src = document.getElementById("imp-src").value.trim(), file = document.getElementById("imp-file").files[0];
      try {
        let body;
        if (file) {
          const buf = new Uint8Array(await file.arrayBuffer());
          let bin = "";
          for (let k = 0; k < buf.length; k += 0x8000) bin += String.fromCharCode(...buf.subarray(k, k + 0x8000));
          body = { upload: btoa(bin), filename: file.name };
        } else if (src) body = { source: src };
        else return;
        toast("fetching…");
        importState.data = await api("/blueprints/import", { method: "POST", body });
        location.hash = link(`blueprint-import/${importState.data.id}`);
      } catch (e) { toast(e.message, true); }
    };
    state.cleanup.push(() => { $main.onclick = null; });
    return;
  }
  const r = importState.data, upd = importState.update;
  const card = (rv, k) => {
    const name = upd || (rv.builtin_name || rv.exists ? `${rv.name}-imported` : rv.name);
    const cur = r.current || {};
    const fileHtml = (rel, text, item = {}) => {
      const changed = upd ? (cur[rel] === undefined ? badge("new", "ok") : cur[rel] === text ? '<span class="muted">unchanged</span>' : badge("changed", "warn")) : "";
      const sc = (item.shellcheck || []).length;
      return `<details class="impfile"${item.script || rel === "blueprint.toml" ? " open" : ""}><summary><span class="mono">${esc(rel)}</span> ${changed}
          ${item.script ? badge("script: runs as root in the guest", "warn") : ""} ${sc ? badge(`shellcheck: ${sc}`, "warn") : ""}</summary>
        ${upd && cur[rel] !== undefined && cur[rel] !== text ? diffHtml(cur[rel], text) : `<pre class="log"${cmMode(rel) ? ` data-lang="${cmMode(rel)}"` : ""}>${esc(text)}</pre>`}
        ${sc ? `<pre class="log sc">${esc(item.shellcheck.join("\n"))}</pre>` : ""}</details>`;
    };
    const src = rv.source || {};
    return `<div class="panel impcard">
      <h2 class="bpsect" style="margin-top:0"><span class="mono">${esc(rv.name)}</span> ${rv.version ? `<span class="muted">v${esc(rv.version)}</span>` : ""}
        ${upd ? `<span class="muted">(this node's: v${esc(r.current_version || "-")})</span>` : ""}</h2>
      ${rv.errors.map((e) => `<div>${badge("problem", "bad")} ${esc(e)}</div>`).join("")}
      <table class="kv"><tbody>
        <tr><th>Source</th><td>${esc(src.kind || "")} <span class="mono">${esc(src.url || src.index || src.image || src.file || (rv.extends ? `(${rv.extends}'s)` : ""))}</span>
          ${src.sha256 ? `<div class="muted">pinned: sha256 <code>${esc(src.sha256)}</code></div>` : src.url || src.index || src.image ? '<div class="muted">not pinned</div>' : ""}</td></tr>
        ${rv.extends ? `<tr><th>Extends</th><td><a href="${bpLink(rv.extends)}">${esc(rv.extends)}</a> <span class="muted">(this node's)</span></td></tr>` : ""}
        ${Object.keys(rv.needs || {}).length ? `<tr><th>Needs</th><td>${Object.entries(rv.needs).map(([n, w]) => `<code>${esc(n)}</code> <span class="muted">${esc(w)}</span>`).join("<br>")}
          <div class="muted">values from this node's <code>blueprint-secrets.toml</code>, never in the blueprint</div></td></tr>` : ""}
        <tr><th>Origin</th><td class="mono">${esc(r.origin)}</td></tr>
      </tbody></table>
      ${fileHtml("blueprint.toml", rv.manifest_text)}
      ${Object.entries(rv.files).map(([rel, item]) => fileHtml(rel, item.text, item)).join("")}
      ${upd ? Object.keys(cur).filter((rel) => rel !== "blueprint.toml" && !(rel in rv.files)).map((rel) => `<div>${badge("removed", "bad")} <span class="mono">${esc(rel)}</span></div>`).join("") : ""}
      ${rv.shellcheck ? "" : '<div class="muted" style="margin-top:6px">shellcheck isn\'t installed on this node: scripts weren\'t checked.</div>'}
      <div class="row" style="margin-top:12px">${upd ? "" : field("Save as", `<input class="text" data-impname="${k}" value="${esc(name)}" autocomplete="off">`)}
        <div class="spacer"></div>${rv.errors.length ? "" : btn(upd ? `Update ${upd}` : rv.exists ? "Save (replaces the custom one)" : "Save as a custom blueprint", { impsave: String(k) }, "primary")}</div></div>`;
  };
  $main.innerHTML = `<a class="back" href="${link(upd ? `blueprint/${encodeURIComponent(upd)}` : "blueprints")}">← ${upd ? esc(upd) : "Blueprints"}</a>
    ${pageHead(upd ? `Update ${esc(upd)}` : "Review the import", { sub: "Read what it brings: its scripts run as root in the machines built from it." })}
    ${r.blueprints.map(card).join("")}`;
  $main.onclick = async (ev) => {
    const b = ev.target.closest("[data-impsave]");
    if (!b) return;
    const k = Number(b.dataset.impsave), rv = r.blueprints[k];
    const name = upd || $main.querySelector(`[data-impname="${k}"]`).value.trim();
    try {
      await api(`/blueprints/import/${r.id}/save`, { method: "POST", body: { dir: rv.dir, name } });
      toast(`${name} saved (not verified here yet)`);
      importState.data = null;
      location.hash = bpLink(name);
    } catch (e) { toast(e.message, true); }
  };
  state.cleanup.push(() => { $main.onclick = null; });
}

// cmReady as other modules set it (an import can't be assigned to).
export function setCmReady(value) { cmReady = value; }
