// wjtest's web UI: Containers: started from an image, watched (Docker page). (ui/app.js loads the modules.)
import { portsPane } from "./ports.js";
import { API, wsUrl, link, state } from "./core.js";
import { api, esc, layoutCtl, toast } from "./helpers.js";
import { badge, btn, holdBtn, infoTip, restoreTab, screenTools } from "./screentools.js";
import { pageRedraw, pageRoot, streamText } from "./runningtabs.js";
import { ago, kindTag, menuSep } from "./views.js";
import { chainLine, menu } from "./hardware.js";
import { packagesHtml } from "./dashboard.js";
import { browseContainer } from "./start.js";
import { layoutStage, startHandoverContainer, terminalAt, wireDragbar, wireStage, wireTabs } from "./activity.js";
import { appearanceFields, appearanceValues, dialog, field, tabsDialog } from "./workbench.js";
import { n0, sizeTxt } from "./disks.js";
import { refreshSoon } from "./theme.js";
import { groupHint } from "./groups.js";

// ---- containers: started from an image, watched (Docker page) ----------------------------
// Start on an image: a new container from it. wjtest's images only with a shell (their own
// command is a test run's session, which needs its mounts); others with their own command,
// or a shell to look around in.
// Containers on another computer are its admins' (the daemon refuses the others): Start shows,
// disabled, saying so, to anyone else.
// Whether this computer is an admin there: its /info says (asked once per computer, by knowAdmin()).
const adminOn = {};
export const adminThere = () => !state.where || !!adminOn[state.where];
export async function knowAdmin() {
  const w = state.where;
  if (!w || w in adminOn) return;
  const info = await api("/info").catch(() => null);
  if (info) adminOn[w] = !!info.admin;
}
const noRemoteStart = (cls = "") => `<button class="${cls}" disabled title="${esc(`Containers on ${state.where} are started by computers with control of it`)}">Start</button>`;
export const startImageBtn = (ref, wjtest) => (!adminThere() ? noRemoteStart()
  : btn("Start", { cstart: ref, cwjtest: wjtest ? "1" : "", title: `A new container from ${ref}` }));
export const startContainerBtn = (name, title, cls = "") => (!adminThere() ? noRemoteStart(cls) : btn("Start", { dact: "start", name, title }, cls));
export async function startContainer(ref, wjtest) {
  // GNOME runs headless in wjtest's images: its desktop starts, with no screen to look at.
  const headless = wjtest && !!(await api(`/docker/image?ref=${encodeURIComponent(ref)}`).catch(() => null))?.headless;
  const opt = (v, label, hint, checked) => `<label class="opt"><input type="radio" name="cmd" value="${v}"${checked ? " checked" : ""}>
    <span><strong>${label}</strong><br><small class="muted">${hint}</small></span></label>`;
  const f = await dialog(`Start a container from ${ref}`, `
    ${field("Name", '<input name="name" placeholder="left empty: one is made up" pattern="[A-Za-z0-9][A-Za-z0-9_.-]{0,100}" autocomplete="off">')}
    ${wjtest ? `<label class="opt"><input type="checkbox" name="desktop" checked><span><strong>With its desktop</strong><br><small class="muted">${headless ? "GNOME runs without a screen here, so there's none to look at; a terminal works either way"
          : "its screen on the container's page, to look at and use; a terminal works either way"}</small></span></label>`
      : `<div class="fld"><span>Runs</span><div class="opts">${opt("own", "The image's own command", "what the image is made to run (a server, say)", true)}
        ${opt("shell", "Only a shell", "kept running doing nothing, to look around in with a terminal", false)}</div></div>`}
    <label class="opt"><input type="checkbox" name="keep"><span>Keep it after it stops <small class="muted">(else it's removed then, with what it wrote)</small></span></label>`,
  { submit: "Start" });
  if (!f) return;
  try {
    const r = await api("/docker/run", { method: "POST", body: { image: ref, name: f.name, keep: !!f.keep, shell: wjtest || f.cmd === "shell",
      ...(wjtest ? { desktop: !!f.desktop } : {}) } });
    toast(`${r.name} started`);
    location.hash = link(`running/container/${encodeURIComponent(r.name)}`);
  } catch (e) { toast(e.message, true); }
}
// Clean up: wjtest's untagged images nothing uses (rebuilds leave the image before behind),
// listed first, removed on confirming.
// An image in detail (the Docker page's Details…), as a disk's on the VMs page.
export const imageDetailBtn = (ref) => btn("Details…", { imgdetail: ref });
// An image's name in the Docker page's trees, opening its details (as a machine's disks do).
export const imageLink = (ref, html) => `<button class="linkish" data-imgdetail="${esc(ref)}" title="details">${html}</button>`;
// A layer's own name (wjtest-tools:<key>; an untagged one: image:<id>), in a tip on its link with
// Copy: what reaches that exact layer (wjtest term --on, run --on), an older one included.
export const layerLink = (ref, html, name) => `<span class="help reftip"><button class="linkish helpanchor" data-imgdetail="${esc(ref)}">${html}</button><span class="helptip" role="tooltip"><code>${esc(name)}</code> <button type="button" class="ecopy" data-copy="${esc(name)}" title="Copy: --on ${esc(name)} reaches this exact layer">Copy</button></span></span>`;
// A Docker image in detail, in tabs as a disk's (tabsDialog): Overview, Files, Settings (its
// target's network: Docker's is per target, every image of it), Packages and Build (its
// layers, environment and labels).
const IMAGE_TAB = "wjtest.imageTab";
export async function imageDetails(ref) {
  let x;
  try { x = await api(`/docker/image?ref=${encodeURIComponent(ref)}`); } catch (e) { toast(e.message, true); return; }
  const t = x.target || x.labels["wjtest.target"] || "";
  const kind = x.layer ? `${x.layer} image${t ? ` of ${esc(t)}` : ""}${x.labels["wjtest.project"] ? ` · ${esc(x.labels["wjtest.project"])}` : ""}` : "";
  const runs = [...x.entrypoint, ...x.cmd].join(" ");
  const row = (k, v) => (v ? `<tr><th>${k}</th><td>${v}</td></tr>` : "");
  const conts = x.containers.map((c) => `${containerLink(c.name, esc(c.name))} ${c.state === "running" ? badge("running", "live") : badge(c.state || "stopped", "")}`).join("<br>");
  const up = x.containers.filter((c) => c.state === "running").length;
  const copy = (v) => ` <button type="button" class="ecopy" data-dcopy="${esc(v)}" title="Copy">Copy</button>`;

  const overview = `<table class="kv"><tbody>
      ${row("Image", `${x.tags.length ? x.tags.map((tg) => `<code>${esc(tg)}</code>`).join(", ") + copy(x.tags[0]) : '<span class="muted">untagged</span>'}`)}
      ${row("Id", `<code>${esc(x.id)}</code>`)}
      ${row("What", kind)}
      ${row("Built on", chainLine(x.chain.filter((c) => c.id !== x.id)))}
      ${row("Created", `${esc(x.created.slice(0, 19).replace("T", " "))} <span class="muted">· ${ago(Date.parse(x.created) / 1000)}</span>`)}
      ${row("Size", `${sizeTxt(x.size)} <span class="muted">(${n0(x.size)} bytes, with what it stands on)</span>`)}
      ${row("Runs", runs ? `<code>${esc(runs)}</code>` : "")}
      ${row("As", [x.user && `user <code>${esc(x.user)}</code>`, x.workdir && `in <code>${esc(x.workdir)}</code>`].filter(Boolean).join(" "))}
      ${row("Platform", esc(x.platform))}
      ${row("Network", t && "network" in x ? `${x.network ? "on" : "off"} <span class="muted">· ${esc(t)}'s setting</span>` : "")}
      ${row("Recipe", x.labels["wjtest.recipe"] ? `<code>${esc(x.labels["wjtest.recipe"])}</code>` : "")}
      ${x.users ? row("Used by", x.users.map((u) => `${esc(u.kind)} ${esc(u.name)}`).join(", ") || '<span class="muted">nothing</span>') : ""}
      ${row("Containers", conts || '<span class="muted">none made from it</span>')}
    </tbody></table>`;

  // Browsing: wjtest's own tagged images (its setup image, its base, a project's).
  const tag = t ? (x.tags.find((tg) => tg === `wjtest-${t}` || tg.startsWith(`wjtest-${t}:`)) || "") : "";
  const browseTag = !tag ? null : tag.includes(":") ? tag.split(":")[1].replace(/^latest$/, "") : "";
  const files = browseTag !== null
    ? `<div class="dtools"><div class="dtool"><button type="button" data-ibrowse="1">Browse files</button><span class="muted">its files, read-only, without starting a container from it</span></div></div>`
    : '<p class="muted">Only wjtest\'s own tagged images can be browsed here (a container made from it can: its Browse files).</p>';

  const settings = t && "network" in x ? `<div class="dset">
      <div class="fld"><span>Network</span><div class="seg">${[["on", "Allowed"], ["off", "Blocked"]].map(([v, l]) =>
        `<label><input type="radio" name="inet" value="${v}"${(v === "on") === x.network ? " checked" : ""}>${l}</label>`).join("")}</div>
        <small class="muted">${infoTip(`For every container of ${esc(t)}, whichever of its images it starts from. Blocked: they start with no network at all. Its images are built with the network either way.`)}</small></div>
      ${"aliases" in x ? `<div class="fld"><span>Aliases</span><input name="ialiases" class="text" value="${esc((x.aliases || []).join(" "))}" placeholder="e.g. xfce" autocomplete="off">
        <small class="muted">Space or comma between them.</small></div>` : ""}
      ${"theme" in x ? `${appearanceFields(x.theme, x.background, "it", false)}
        <small class="muted">${infoTip(`A window manager only, so the background is the screen behind the windows; dark is GTK's and libadwaita's.${t === "debian-13-kde-wayland" ? " KWin on its own draws no background here." : ""}`)}</small>` : ""}</div>
    <div class="dfoot"><span class="muted">From the next container started; running ones keep what they have.</span><div class="spacer"></div><button type="button" class="primary" data-dsave="1">Save settings</button></div>` : "";

  const pk = [x.packages.length ? `<div><strong>wjtest's packages</strong> <span class="muted">(${x.packages.length})</span><pre class="log">${esc(x.packages.join("\n"))}</pre></div>` : "",
    x.base_packages ? packagesHtml(x.base_packages).replace("<details>", "<details open>") : ""].join("");
  const build = `<div><strong>Layers</strong> <span class="muted">(${x.layers.length}, newest first)</span></div>
    <table class="files"><tbody>${x.layers.map((l) => `<tr><td class="num">${esc(l.size)}</td><td class="mono">${esc(l.created_by)}</td></tr>`).join("")}</tbody></table>
    ${x.env.length ? `<details><summary>Environment <span class="muted">(${x.env.length})</span></summary><pre class="log">${esc(x.env.join("\n"))}</pre></details>` : ""}
    ${Object.keys(x.labels).length ? `<details><summary>Labels <span class="muted">(${Object.keys(x.labels).length})</span></summary><pre class="log">${esc(Object.entries(x.labels).map(([k, v]) => `${k}=${v}`).join("\n"))}</pre></details>` : ""}`;

  const tabs = [["overview", "Overview", overview], ["files", "Files", files], settings ? ["settings", "Settings", settings] : null,
    pk ? ["packages", "Packages", pk] : null, ["build", "Build", build]].filter(Boolean);
  const summary = `<div class="dsum">${kindTag(x.layer === "project" ? "layer" : x.layer || "image", x.layer ? undefined : "image")}
    ${t ? `<span class="dsumlabel">${esc(t)}</span>` : ""}${up ? badge(`${up} running`, "live") : ""}${t && x.network === false ? badge("no network", "") : ""}
    <span class="spacer"></span><span class="muted">${sizeTxt(x.size)} · ${esc(x.platform)}</span></div>`;
  await tabsDialog(x.tags[0] || x.id, summary, tabs, { memo: IMAGE_TAB, onClick: async (ev, dlg) => {
    if (ev.target.closest("[data-ibrowse]")) {
      dlg.close();
      browseContainer({ cbrowse: t, image: browseTag });
      return;
    }
    if (ev.target.closest("[data-dsave]")) {
      const on = dlg.querySelector("[name=inet]:checked")?.value !== "off";
      const look = "theme" in x ? appearanceValues(dlg, "it", false) : {};
      if ("aliases" in x) look.aliases = (dlg.querySelector("[name=ialiases]")?.value || "").split(/[\s,]+/).filter(Boolean);
      try {
        const r = await api(`/containers/${encodeURIComponent(t)}`, { method: "PATCH", body: { network: on, ...look } });
        toast(`${t}: network ${r.network ? "allowed" : "blocked"}${"theme" in x ? `, ${r.theme || "its own"} theme, ${r.background || "its own"} background` : ""}, from its next container`);
        dlg.close();
        refreshSoon(0);
      } catch (e) { toast(e.message, true); }
    }
  } });
}
export const containerLink = (name, html) => `<a href="${link(`running/container/${encodeURIComponent(name)}`)}" title="watch: its output and a terminal">${html}</a>`;

// A container's page: its state and actions, its output as it comes, terminals in it, facts.
export async function viewContainer(name) {
  const redraw = pageRedraw(), root = pageRoot();
  let [x] = await Promise.all([api(`/docker/containers/${encodeURIComponent(name)}`), knowAdmin()]);
  // The bar: its name, state and image; its actions at the right (as a VM's watch page has them).
  const head = (x) => {
    // Paused (docker pause): its processes frozen, kept in memory until resumed (not across an
    // engine restart or a reboot).
    const paused = x.state === "paused";
    const st = paused ? badge("paused", "run") : x.running ? badge("running", "live") : badge(x.state || "stopped", x.state === "exited" && x.exit_code ? "bad" : "");
    return `<h2 style="margin:0">${kindTag("container", "container")} ${esc(x.name)}</h2> ${st}${x.state === "exited" ? ` <span class="muted">exit ${esc(x.exit_code)}</span>` : ""}
      <span class="muted" title="${esc(x.image_id)}">from ${esc(x.image)}${x.auto_remove ? " · removed when it stops" : ""}</span>`;
  };
  const panel = (x) => {
    const paused = x.state === "paused";
    const gone = x.auto_remove ? " It's removed when it stops, with what it wrote." : "";
    if (groupHint(x.name)) return groupHint(x.name);
    const stop = x.auto_remove ? holdBtn("Stop", { dact: "stop", name: x.name, confirm: `Stop ${x.name}?${gone}` }) : btn("Stop", { dact: "stop", name: x.name });
    const acts = paused
      ? btn("Resume", { dact: "unpause", name: x.name, title: "Carry on where it was paused" }, "primary") + stop
      : x.running ? btn("Pause", { dact: "pause", name: x.name, title: "Freeze its processes where they are: Resume carries on (kept in memory, not across an engine restart or a reboot)" }) + stop
        : startContainerBtn(x.name, "Start it again: the same container, what it wrote still there", "primary");
    return acts + menu([x.running && !paused ? btn("Restart", { dact: "restart", name: x.name }) : "", menuSep,
      holdBtn("Remove", { dact: "remove", name: x.name, confirm: `Remove ${x.name} and what it wrote? The image stays.` })]);
  };
  const facts = (x) => `<dl class="facts">
      <dt>Image</dt><dd><code>${esc(x.image)}</code> <span class="muted mono">${esc(x.image_id)}</span></dd>
      <dt>Id</dt><dd class="mono">${esc(x.id)}</dd>
      <dt>Runs</dt><dd><code>${esc([...x.entrypoint, ...x.cmd].join(" ") || "(the image's own)")}</code></dd>
      <dt>Created</dt><dd>${esc(x.created.slice(0, 19).replace("T", " "))}</dd>
      ${x.started && !x.started.startsWith("0001") ? `<dt>Started</dt><dd>${esc(x.started.slice(0, 19).replace("T", " "))}</dd>` : ""}
      ${x.ports.length ? `<dt>Ports</dt><dd><code>${x.ports.map(esc).join(", ")}</code></dd>` : ""}
      <dt>Removed</dt><dd>${x.auto_remove ? "when it stops (--rm)" : "only when removed"}</dd></dl>`;
  // Its screen, when it publishes VNC (a wjtest image started with its desktop, a watched test
  // run): the page fills the window as a VM's does, the screen taking what the bar and the tabs
  // leave. Without one, the tabs take it.
  const screen = x.running && x.vnc_port;
  root.innerHTML = `
    <div class="istage${screen ? "" : " noscreen"}" id="istage">
      <div class="ibar" id="ibar"><div class="ibarstart"><a class="back" href="${link("machines/docker")}" style="margin:0">← Docker</a><div class="laysw" id="layoutsw"></div><div class="laysw" id="scrtools"></div></div>
        <div class="row" id="ihead">${head(x)}</div>
        <span class="muted viewnote" id="cnote">${x.running && x.headless ? "GNOME runs without a screen here" : ""}</span>
        <div class="spacer"></div><div class="row lact" id="ipanel">${panel(x)}</div></div>
      ${screen ? '<div class="viewbox"><div class="viewer big" id="cviewer"><span class="muted">connecting…</span></div></div>' : ""}
    </div>
    ${screen ? '<div class="dragbar" id="dragbar" title="drag to resize"></div>' : ""}
    <div class="tabs ctabs${screen ? "" : " cfull"}" id="tabs" data-memo="container:${esc(name)}">
      <div class="tabbar" id="tabbar">
        <button class="tab on" data-tab="console">Console</button>${state.where ? "" : '<button class="tab" data-tab="ports">Ports<span class="tdot" title="No port open"></span></button>'}
        ${x.running ? '<button class="tab add" id="addterm" title="a shell in the container (docker exec)">+ Terminal</button>' : ""}
        <div class="spacer"></div><button class="tab" data-tab="info">Info</button>
      </div>
      <div class="tabpanes" id="tabpanes">
        <div class="pane" data-pane="console"><pre class="log" id="console"></pre></div>
        ${state.where ? "" : '<div class="pane info" data-pane="ports" hidden><div id="cports"><span class="muted">…</span></div></div>'}
        <div class="pane info" data-pane="info" hidden id="cinfo">${facts(x)}</div>
      </div>
    </div>`;
  document.body.classList.add("fill");
  const lookTerms = wireTabs((el, cb, cwd, keep) => terminalAt(`/docker/containers/${encodeURIComponent(name)}/terminal${cwd ? `?cwd=${encodeURIComponent(cwd)}` : ""}`,
    el, cb, "", keep), `/docker/containers/${encodeURIComponent(name)}/terminals`);
  if (!state.where) portsPane(`/docker/containers/${encodeURIComponent(name)}`, "container", document.getElementById("cports"));
  if (x.running) startHandoverContainer(name);
  restoreTab(`container:${name}`);           // drawn again (it started or stopped): the tab it was on
  if (screen) { wireDragbar(); wireStage(); }
  const out = document.getElementById("console");
  streamText(`${API}${state.base}/docker/containers/${encodeURIComponent(name)}/logs?follow=1`, out).then(() => {
    if (!out.textContent) out.innerHTML = '<span class="muted">No output (yet).</span>';
  });
  state.refresh = async () => {
    let y;
    try { y = await api(`/docker/containers/${encodeURIComponent(name)}`); } catch (e) {
      document.getElementById("ihead").innerHTML = `<h2 style="margin:0">${esc(name)}</h2> ${badge("gone", "warn")} <span class="muted">it no longer exists</span>`;
      document.getElementById("ipanel").innerHTML = "";
      document.querySelector("#addterm")?.remove();
      return;
    }
    if (y.running !== x.running || !!y.vnc_port !== !!x.vnc_port) { redraw(); return; }   // the terminal, the log and the screen come or go
    x = y;
    document.getElementById("ihead").innerHTML = head(x);
    document.getElementById("ipanel").innerHTML = panel(x);
    document.getElementById("cinfo").innerHTML = facts(x);
    lookTerms();
    if (screen) layoutStage();
  };
  if (!screen) { layoutCtl(`container:${name}`, null); return; }
  const viewer = document.getElementById("cviewer");
  const ctl = containerScreen(name, viewer);
  const st = screenTools({ path: `screenpop/container/${encodeURIComponent(name)}`, viewer, bar: document.getElementById("scrtools"),
    clip: { input: true, rfb: () => ctl.rfb(), path: `/docker/containers/${encodeURIComponent(name)}`, what: "container" },
    note: (t) => { const el = document.getElementById("cnote"); if (el) el.textContent = t; } });
  layoutCtl(`container:${name}`, st.wrap(ctl));
}

// A container's screen (its VNC, relayed by wjtestd); the desktop may still be starting. Its
// start and stop, for the page's layout (tabs only: disconnected).
function containerScreen(name, viewer) {
  const note = (t) => { const el = document.getElementById("cnote"); if (el) el.textContent = t; };
  let tries = 0, rfb = null, gone = false, on = false;
  const connect = async () => {
    if (!on || !viewer.isConnected) return;
    const { default: RFB } = await import("/ui/vendor/novnc/core/rfb.js");
    viewer.innerHTML = "";
    rfb = new RFB(viewer, await wsUrl(`${state.base}/docker/containers/${encodeURIComponent(name)}/vnc`), { wsProtocols: ["binary"] });
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    gone = false;
    rfb.addEventListener("connect", () => { tries = 0; note("live: the keyboard and mouse go to the container"); });
    rfb.addEventListener("disconnect", () => {
      gone = true;
      if (!on) return;
      // Its desktop starts a few seconds after the container: tried again for a while.
      if (viewer.isConnected && tries++ < 15) { note("waiting for its desktop…"); setTimeout(connect, 2000); }
      else note("its screen isn't answering: see its Console tab");
    });
  };
  return {
    rfb: () => (on && !gone ? rfb : null),
    start: async () => { on = true; tries = 0; await connect(); },
    stop: () => { on = false; if (rfb && !gone) rfb.disconnect(); note("the screen is hidden and disconnected: the layout buttons show it again"); },
  };
}

export async function containerAction(d) {
  try {
    if (d.dact === "remove") {
      await api(`DELETE /docker/containers/${encodeURIComponent(d.name)}`);
      toast(`${d.name} removed`);
      refreshSoon(0);                  // its page (a Running tab) says it's gone
      return;
    }
    await api(`/docker/containers/${encodeURIComponent(d.name)}/${d.dact}`, { method: "POST" });
    toast(`${d.name}: ${{ start: "started", stop: "stopped", restart: "restarted", pause: "paused", unpause: "resumed" }[d.dact]}`);
    refreshSoon(0);
  } catch (e) { toast(e.message, true); }
}
