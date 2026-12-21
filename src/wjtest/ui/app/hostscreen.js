// wjtest's web UI: The node's own screen. (ui/app.js loads the modules.)
import { wsUrl, state } from "./core.js";
import { api, esc, layoutCtl, toast } from "./helpers.js";
import { btn, guardBtn, pageHead, restoreTab, screenTools } from "./screentools.js";
import { pageRedraw, pageRoot } from "./runningtabs.js";
import { hubBack } from "./machines.js";
import { viewNote, wireDragbar, wireStage, wireTabs } from "./activity.js";
import { takeTyped } from "./running.js";
import { onLan } from "./theme.js";
import { typeInto } from "./clipboard.js";

// ---- the node's own screen ---------------------------------------------
// The host's desktop (macOS Screen Sharing, wayvnc, x11vnc), relayed by wjtestd, which logs in
// with the password it holds. The node's own user has input; elsewhere input goes to the host
// lease's holder (admins, or everyone with host_screen = "users"); admins watch.
// Whether the host's screen is worth showing: on a remote computer, or on this one from a
// device paired over the LAN (the https UI). Not in this machine's own browser: a mirror.
export const hostScreenUseful = () => !!state.where || onLan();

// The pointer until the server sends its own shape: an arrow, as TigerVNC, RealVNC and Remmina
// show. noVNC starts with none (an empty cursor), and a server that never sends one (macOS Screen
// Sharing doesn't draw the pointer into the picture) leaves the pointer invisible. X: outline,
// o: fill, hotspot at the tip. A shape the server sends replaces it.
const ARROW = ["X..........", "XX.........", "XoX........", "XooX.......", "XoooX......", "XooooX.....",
  "XoooooX....", "XooooooX...", "XoooooooX..", "XooooooooX.", "XoooooXXXXX", "XooXooX....",
  "XoX.XooX...", "XX..XooX...", "X....XooX..", ".....XooX..", "......XX..."];
export const arrowCursor = (rfb) => {
  if (typeof rfb._updateCursor !== "function") { rfb.showDotCursor = true; return; }   // noVNC's own fallback: a dot
  const w = ARROW[0].length, h = ARROW.length, px = new Uint8Array(w * h * 4);
  ARROW.join("").split("").forEach((c, i) => {
    if (c === ".") return;
    const v = c === "X" ? 0 : 255;
    px.set([v, v, v, 255], i * 4);
  });
  rfb._updateCursor(px, 0, 0, w, h);
};
// Failed connections in a row to each screen (it never came up): after SCREEN_TRIES, a Retry
// button instead of trying again every 1.5 s.
const screenFails = {};
const SCREEN_TRIES = 3;

export async function viewScreen() {
  const redraw = pageRedraw(), root = pageRoot();
  if (!hostScreenUseful()) {
    root.innerHTML = `${pageHead("Screen")}<div class="panel"><p style="margin-top:0">This is the screen of the computer picked at the top:
      a remote computer's own desktop (its macOS Screen Sharing, wayvnc or x11vnc), relayed by wjtestd.</p>
      <p class="muted" style="margin-bottom:0">On this machine it would show this desktop inside itself. Pick a remote computer at the top to see
      its screen; a device paired with this machine sees this one's here.</p></div>`;
    return;
  }
  const x = await api("/host/screen");
  const where = state.where || "this machine";
  const memo = `screen:${state.where || ""}`;
  const mine = x.lease;
  const holderTxt = x.holder ? `<strong>${esc(x.holder)}</strong> has control${x.pair ? ` (paired with ${esc(x.pair)})` : ""}` : "no one has control";
  let acts = "";
  if (mine && mine.state === "active") acts = btn("Release control", { srelease: mine.id }, "primary");
  else if (mine) acts = `<span class="muted">waiting for control${x.position ? ` (#${x.position})` : ""}</span>` + btn("Stop waiting", { srelease: mine.id });
  else if (x.may_lease) acts = btn("Take control", { stake: "1", title: "the keyboard and mouse go to the host: an exclusive lease, queued, timed like a VM's" }, "primary");
  const notes = {
    input: state.where ? "live: the keyboard and mouse go to the host" : "live: this machine's own screen (local user)",
    watch: "view only: input goes to whoever holds control" + (x.may_lease && !mine ? " (Take control)" : ""),
  };
  const control = `<dl class="facts">
      <dt>Control</dt><dd>${holderTxt}${x.queued ? ` <span class="muted">· ${x.queued} waiting</span>` : ""}</dd>
      <dt>Access</dt><dd>${x.access === "input" ? "keyboard and mouse" : x.access === "watch" ? "view only" : "none"}
        ${mine && mine.state === "active" ? `<span class="muted">· lease ${esc(mine.id)}: released when idle, like a VM lease</span>` : ""}</dd>
      <dt>Who may</dt><dd>host_screen = <code>${esc(x.policy)}</code> <span class="muted">(${{ admins: "computers with control may take control", users: "every paired computer may take control", off: "no one remote" }[x.policy]})</span></dd>
    </dl>`;
  const settings = x.manage ? `<dl class="facts">
      <dt>VNC server</dt><dd><code>${esc(x.vnc)}</code> ${x.server ? `<span class="badge ok">${esc(x.server)}</span>` : '<span class="badge bad">nothing answers</span>'}</dd>
      <dt>Password</dt><dd>${x.password ? '<span class="badge ok">set</span>' : '<span class="badge warn">not set</span>'}
        <form id="spw" class="row" style="display:inline-flex;gap:6px;margin-left:8px"><input type="password" name="pw" placeholder="the server's VNC password" autocomplete="new-password">
        <button>${x.password ? "Change" : "Set"}</button>${x.password ? guardBtn("Remove", { spwclear: "1", tip: "wjtest can't connect to this screen if its server asks for the password." }) : ""}</form></dd>
    </dl>${x.server ? "" : `<p class="muted asmall">Nothing answers at ${esc(x.vnc)}. On macOS: System Settings › General › Sharing › Screen Sharing, with
      “VNC viewers may control screen with password” (a node's install can set it up). On Linux: wayvnc or x11vnc on 127.0.0.1.</p>`}`
    : '<p class="muted">Only a computer with control of this one sees its screen settings.</p>';
  root.innerHTML = `
    <div class="istage" id="istage">
      <div class="ibar" id="ibar"><div class="ibarstart"><a class="back" href="${hubBack()}" style="margin:0">← Machines</a><div class="laysw" id="layoutsw"></div><div class="laysw" id="scrtools"></div></div>
        <div class="row" id="ihead"><h2 style="margin:0">Screen</h2> <span class="muted">${esc(where)}</span> <span class="muted">· ${holderTxt}</span></div>
        <span class="muted viewnote" id="viewnote"></span>
        <div class="spacer"></div><div class="row lact" id="ipanel">${acts}</div></div>
      <div class="viewbox"><div class="viewer big" id="sviewer"><span class="muted">${x.access ? "connecting…" : "no access to this screen"}</span></div></div>
    </div>
    <div class="dragbar" id="dragbar" title="drag to resize"></div>
    <div class="tabs" id="tabs" data-memo="${esc(memo)}">
      <div class="tabbar" id="tabbar">
        <button class="tab on" data-tab="control">Control</button><button class="tab" data-tab="settings">Settings</button>
        <div class="spacer"></div><button class="tab" data-tab="info">Info</button>
      </div>
      <div class="tabpanes" id="tabpanes">
        <div class="pane info" data-pane="control">${control}</div>
        <div class="pane info" data-pane="settings" hidden>${settings}</div>
        <div class="pane info" data-pane="info" hidden><p class="muted" id="viewlong"></p></div>
      </div>
    </div>`;
  document.body.classList.add("fill");
  wireTabs(() => {});
  restoreTab(memo);
  wireDragbar();
  wireStage();
  root.onclick = async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    try {
      if (b.dataset.stake) { const l = await api("/host/screen/lease", { method: "POST" }); toast(l.state === "active" ? "control granted" : `waiting for control (#${l.position})`); redraw(); }
      else if (b.dataset.srelease) { await api(`/leases/${b.dataset.srelease}`, { method: "DELETE" }); toast("released"); redraw(); }
      else if (b.dataset.spwclear) { ev.preventDefault(); await api("/host/screen/password", { method: "PUT", body: { password: "" } }); toast("password removed"); redraw(); }
    } catch (e) { toast(e.message, true); }
  };
  document.getElementById("spw")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const pw = ev.target.pw.value;
    if (!pw) return;
    try { await api("/host/screen/password", { method: "PUT", body: { password: pw } }); toast("password set"); redraw(); } catch (e) { toast(e.message, true); }
  });
  state.cleanup.push(() => { root.onclick = null; });
  // Who holds it, every 3 s: a change (taken, released, granted) draws the page again.
  const sig = JSON.stringify([x.holder, x.access, mine?.state, x.position]);
  state.timers.push(setInterval(async () => {
    try {
      const y = await api("/host/screen");
      if (JSON.stringify([y.holder, y.access, y.lease?.state, y.position]) !== sig) redraw();
    } catch (_) { /* next time */ }
  }, 3000));
  if (!x.access) { layoutCtl(memo, null); return; }
  const viewer = document.getElementById("sviewer");
  const idle = { start: () => {}, stop: () => {} };
  const stopped = (title, body) => {
    viewer.innerHTML = `<div class="sdown"><p><strong>${title}</strong></p>${body}${btn("Retry", { sretry: "1" })}</div>`;
    viewer.querySelector("[data-sretry]").addEventListener("click", () => { delete screenFails[memo]; redraw(); });
  };
  if (x.manage && !x.server) {
    viewNote("no server", `nothing answers at ${x.vnc}`);
    stopped(`No screen server on ${esc(where)}`, `<p class="muted">Nothing answers at <code>${esc(x.vnc)}</code>. On macOS: System Settings › General ›
      Sharing › Screen Sharing, with “VNC viewers may control screen with password” (a node's install can set it up).
      On Linux: x11vnc for an X11 desktop, wayvnc for a Wayland one, on 127.0.0.1. Then set its password in the Settings tab.</p>`);
    layoutCtl(memo, idle);   // the screen's place stays, with why
    return;
  }
  if ((screenFails[memo] || 0) >= SCREEN_TRIES) {
    viewNote("disconnected", "the screen didn't come up");
    stopped(`${esc(where)}'s screen didn't come up`, `<p class="muted">${SCREEN_TRIES} tries in a row ended before a picture.
      ${x.problem ? `wjtestd says: ${esc(x.problem)}.` : "The Settings tab says what wjtestd sees (for computers with control)."}</p>`);
    layoutCtl(memo, idle);
    return;
  }
  // The screen: connected while it's shown (the layout buttons hide and disconnect it).
  let rfb = null, gone = true, on = false;
  const start = async () => {
    on = true;
    const { default: RFB } = await import("/ui/vendor/novnc/core/rfb.js");
    if (!on || !viewer.isConnected) return;
    viewer.innerHTML = "";
    rfb = new RFB(viewer, await wsUrl(`${state.base}/host/screen/vnc`), { wsProtocols: ["binary"] });
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    rfb.focusOnClick = true;
    rfb.viewOnly = x.access !== "input";        // wjtestd drops a watcher's input anyway
    arrowCursor(rfb);
    gone = false;
    let up = false;
    viewNote(x.access === "input" ? "live" : "view only", notes[x.access]);
    rfb.addEventListener("connect", () => {
      up = true;
      delete screenFails[memo];
      // What an install panel's "Type on its screen" asked for: typed into what has the focus
      // there (a terminal), not Enter. Without control, kept for when there's control.
      if (x.access !== "input") return;
      const text = takeTyped(`wjtest.screentype:${state.base}`);
      if (text) setTimeout(async () => { rfb.focus(); if (await typeInto(rfb, text)) toast("typed into its screen: check it there, then press Enter"); }, 800);
    });
    rfb.addEventListener("disconnect", (e) => {
      gone = true;
      if (!on || !viewer.isConnected) return;
      if (!up) screenFails[memo] = (screenFails[memo] || 0) + 1;
      // Closed by wjtestd: control changed hands (reconnect with the new rights), or why it couldn't log in.
      viewNote("disconnected", e.detail?.clean === false ? "the connection to the host's screen ended" : "reconnecting…");
      setTimeout(() => { if (on && viewer.isConnected) redraw(); }, 1500);
    });
  };
  const stop = () => {
    on = false;
    if (rfb && !gone) rfb.disconnect();
    viewNote("screen hidden", "the screen is hidden and disconnected: the layout buttons show it again");
  };
  const st = screenTools({ path: "screenpop/host", viewer, bar: document.getElementById("scrtools"),
    clip: { input: x.access === "input", rfb: () => (gone ? null : rfb) },
    note: (t) => viewNote(t, "the screen shows in a browser window of its own; it comes back here when that window closes") });
  layoutCtl(memo, st.wrap({ start, stop }));
}
