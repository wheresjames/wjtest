// wjtest's web UI: Installing by hand. (ui/app.js loads the modules.)
import { $main, wsUrl, link, state, vncColours } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, holdBtn, infoTip, onNode, pageHead, screenTools } from "./screentools.js";
import { hubBack } from "./machines.js";
import { runDur } from "./start.js";
import { copyText, dlProgress } from "./errors.js";
import { route } from "./routing.js";
import { dialog } from "./workbench.js";

// ---- installing by hand -----------------------------------------
// A machine's install VM: its screen, the bootstrap line to run in it once installed, what it
// reported. The build (vm create) waits for the VM to power off after the bootstrap.
let installRfb = null;
// Text typed into a VNC screen: QEMU's VNC server takes keys as keys, so a capital or a shifted
// symbol needs Shift held (a US keyboard's: what the bootstrap lines are written in).
const SHIFTED = '~!@#$%^&*()_+{}|:"<>?';
export function typeInto(rfb, text) {
  const XK_Shift_L = 0xffe1, XK_Return = 0xff0d;
  for (const ch of text) {
    if (ch === "\n") { rfb.sendKey(XK_Return, "Enter"); continue; }
    const shift = (ch >= "A" && ch <= "Z") || SHIFTED.includes(ch);
    if (shift) rfb.sendKey(XK_Shift_L, "ShiftLeft", true);
    rfb.sendKey(ch.codePointAt(0), null);
    if (shift) rfb.sendKey(XK_Shift_L, "ShiftLeft", false);
  }
}
export async function viewInstall(guest) {
  const x = await api(`/images/${encodeURIComponent(guest)}/install`);
  const t = (state.targets?.vms || []).find((v) => v.guest === guest);
  const jobId = x.job || (t?.building || []).find((b) => b.action !== "setup")?.id;
  x.lines ??= {};
  const line = (label, cmd, hint) => `<div class="iline"><div class="muted asmall">${label}</div><div class="row"><code class="mono">${esc(cmd)}</code>${btn("Copy", { icopy: cmd })}${x.vnc ? btn("Type it in", { itype: cmd, title: "Types it into the machine's screen (not Enter: check it, then press Enter there)" }) : ""}</div>${hint ? `<div class="muted asmall">${hint}</div>` : ""}</div>`;
  const status = x.finishing && x.installing ? `${badge("finishing", "run")} <span class="muted">it's been asked to shut down; then it becomes a plain machine</span><div id="istopnow"></div>`
    : x.preparing && !x.installing ? `${badge("getting ready", "run")} <span class="muted">${x.macos ? "macOS downloads and installs first (about 10 minutes from its restore image)" : "the ISO downloads first"}, then its screen appears here</span><div id="idl"></div>`
    : x.report ? `${badge("bootstrapped", "ok")} <strong>${esc(x.report.name || x.report.id || "")}</strong> <span class="muted">· ${esc(x.report.package_manager || x.report.family || "")} · ${x.kind === "ipsw" ? "wjtest carries on over SSH" : "powering off, then wjtest takes it from here"}</span>`
    : x.installing ? `${badge("installing", "run")} <span class="muted">from ${esc(x.source || "")}${x.started ? ` · ${runDur(Date.now() / 1000 - x.started)}` : ""}</span>`
      : `${badge("not installing", "")} <span class="muted">the install VM isn't running</span>`;
  $main.innerHTML = `<a class="back" href="${hubBack()}">← Machines</a>${pageHead(`Installing ${esc(guest)}`, { small: onNode(),
      acts: `${x.vnc ? '<div class="laysw" id="scrtools"></div>' : ""}${jobId ? btn("Log", { href: link(`job/${jobId}`) }) : ""}${x.installing && !x.report && !x.finishing && x.kind !== "ipsw" ? btn("Finish as it is…", { ifinish: guest, title: "Keep the disk as it is, without wjtest tools (screen access only); they can be installed later" }) : ""}${x.installing ? holdBtn("Stop install", { istop: guest, confirm: `Stop installing ${guest}? Its build stops and the unfinished disk is discarded.` }) : ""}` })}
    <div class="instgrid">
      <div class="panel instscreen"><div id="iviewer" class="iviewer">${x.vnc ? "" : `<div class="empty">${x.installing ? "connecting…" : x.preparing ? "Getting ready: its screen appears here when the install VM starts." : "No screen: the install VM isn't running."}</div>`}</div></div>
      <div class="instside">
        <div class="panel"><div id="istatus">${status}</div></div>
        <div class="panel"><h3 class="dfile" style="margin-top:0">1. ${x.kind === "ipsw" ? "Set it up" : "Install it"}</h3>
          ${x.kind === "ipsw" ? `<p class="muted asmall">macOS is installed; in the screen, Setup Assistant as on a new Mac, any choices
            (language, Apple Account or not, the rest). One thing it needs: the account named <code>${esc(x.account?.[0] || "tester")}</code>,
            password <code>${esc(x.account?.[1] || "tester")}</code> (wjtest's setup and its tests use it).</p>`
          : `<p class="muted asmall">In the screen: the installer, as on a real computer. ${x.kind === "iso" ? "Its disk is the empty one; let it reboot into the installed system when it's done." : "It boots the disk image as it is."}
            Give it a network (DHCP), and an SSH server if it offers one.</p>`}
          ${x.kind === "ipsw" ? `<h3 class="dfile">2. Let wjtest in</h3>
          <p class="muted asmall">At its desktop: Terminal (Finder › Applications › Utilities), then this line. It asks for
            <code>${esc(x.account?.[0] || "tester")}</code>'s password.</p>
          ${line("Terminal", x.lines.macos || "")}
          <p class="muted asmall">wjtest carries on by itself after it. ${infoTip("It gives wjtest its way in (SSH over the VM's own socket) and its key. wjtest then does its setup, System Integrity Protection off in recoveryOS, its permissions, and the disk becomes the machine's base.")}</p></div>`
          : `<h3 class="dfile">2. Install wjtest tools</h3>
          <p class="muted asmall">Once it's installed and running, as root in it (a terminal, or its text console):</p>
          ${x.windows ? line("Windows: an elevated PowerShell", x.lines.windows) : `${line("Linux", x.lines.linux)}${line("without curl or sudo", x.lines.linux_wget)}`}
          <p class="muted asmall">The machine powers off when done. ${infoTip(`It creates the <code>tester</code> user with wjtest's key, makes sure SSH runs, tells wjtest what the system is, and powers off. wjtest then takes the disk as the machine's base${x.windows ? "" : ", and adds its setup when it knows the package manager"}.`)}</p></div>`}
      </div>
    </div>`;
  $main.onclick = async (ev) => {
    const b = ev.target.closest("button");
    if (b?.dataset.icopy) await copyText(b.dataset.icopy);
    if (b?.dataset.itype && !installRfb) toast("Its screen is in a window of its own: type it there (Copy, then paste)", true);
    if (b?.dataset.itype && installRfb) {
      // Typed key by key (the machine's clipboard isn't this browser's); Enter is the person's.
      typeInto(installRfb, b.dataset.itype);
      installRfb.focus();
      toast("typed into its screen: check it there, then press Enter");
    }
    if (b?.dataset.ifinish) {
      const blankNote = x.blank ? `<p>${badge("blank disk", "warn")} Nothing is installed on its disk yet: without the ISO, its VMs boot nothing.</p>` : "";
      const f = await dialog(`Finish ${guest} as it is`, `<p style="margin-top:0">The install VM ${x.blank ? "is stopped (its disk is blank: nothing to lose)" : "is asked to shut down"}, and its disk becomes the machine, as it is:
          without wjtest tools: screen access only (no SSH, no checks). Its menu's <strong>Install wjtest tools</strong> can add them later.</p>${blankNote}
        ${x.has_iso ? `<label class="opt"><input type="checkbox" name="keep"${x.blank ? " checked" : ""}><span>Keep the ISO attached
          <small class="muted">its VMs ${x.blank ? "boot the live CD (a live machine: each starts fresh), the disk a scratch disk" : "boot the disk, the CD there too"}</small></span></label>` : ""}`,
        { submit: "Finish" });
      if (!f) return;
      try {
        const r = await api(`/images/${encodeURIComponent(guest)}/install/finish`, { method: "POST", body: { keep_iso: !!f.keep } });
        toast(r.stopped ? `${guest}: a plain machine${f.keep ? ", booting its ISO" : ""}` : `${guest}: shutting down, then a plain machine`);
        route();
      } catch (e) { toast(e.message, true); }
    }
    if (b?.dataset.istop && b.dataset.held) {
      try { await api(`/images/${encodeURIComponent(b.dataset.istop)}/install/stop`, { method: "POST" }); toast(`${b.dataset.istop}: install stopped`); }
      catch (e) { toast(e.message, true); }
    }
  };
  state.cleanup.push(() => { $main.onclick = null; });
  if (x.vnc) {
    const viewer = document.getElementById("iviewer");
    let rfb = null, gone = true, on = false;
    const start = async () => {
      on = true;
      const { default: RFB } = await import("/ui/vendor/novnc/core/rfb.js");
      if (!on || !viewer.isConnected) return;
      viewer.innerHTML = "";
      rfb = new RFB(viewer, await wsUrl(`${state.base}/images/${encodeURIComponent(guest)}/install/vnc`), { wsProtocols: ["binary"] });
      vncColours(rfb, viewer);
      rfb.scaleViewport = true;
      rfb.focusOnClick = true;
      gone = false;      // closed by the other end (the install VM stopped)
      rfb.addEventListener("disconnect", () => { gone = true; });
      installRfb = rfb;
    };
    const stop = () => { on = false; installRfb = null; if (rfb && !gone) rfb.disconnect(); };
    // Full screen and its own window (no focus: the page has no tabs to fold).
    const ctl = screenTools({ path: `screenpop/install/${encodeURIComponent(guest)}`, viewer, bar: document.getElementById("scrtools") }).wrap({ start, stop });
    state.cleanup.push(() => ctl.stop());
    ctl.start();
  }
  // Its state, every 2 s: reported, finished (the machine's page), or stopped.
  state.timers.push(setInterval(async () => {
    try {
      const y = await api(`/images/${encodeURIComponent(guest)}/install`);
      const el = document.getElementById("istatus");
      // Asked to shut down a minute ago and still running: it ignores the power button.
      if (y.finishing && y.installing && !x.finishWait) x.finishWait = Date.now();
      const sn = document.getElementById("istopnow");
      if (sn && x.finishWait && Date.now() - x.finishWait > 60000 && !sn.firstChild) {
        sn.innerHTML = `<p class="muted asmall">It hasn't shut down. ${holdBtn("Stop it now", { istop: guest, confirm: "Stop it the hard way? Its disk may be left inconsistent (as when a computer loses power)." })}</p>`;
      }
      if (x.installing && !y.installing && y.finishing === false && x.finishing) { route(); return; }
      // Ready now (the ISO downloaded, the VM started): the page again, with its screen.
      if (!x.installing && y.installing) { route(); return; }
      if (x.preparing && !y.installing) {
        const dl = document.getElementById("idl");
        if (dl) { try { const a = await api("/downloads/active"); dl.innerHTML = a.map((z) => dlProgress(z)).join(""); } catch (_) { /* next time */ } }
        if (!y.preparing) { route(); return; }      // the build ended before the VM started (failed, cancelled)
      }
      if (y.report && !x.report && el) { x.report = y.report; el.innerHTML = `${badge("bootstrapped", "ok")} <strong>${esc(y.report.name || y.report.id || "")}</strong> <span class="muted">· powering off, then wjtest takes it from here</span>`; }
      if (x.installing && !y.installing) { toast(`${guest}: the install VM has stopped${y.report ? ": wjtest carries on (Log)" : ""}`); route(); }
    } catch (_) { /* next time */ }
  }, 2000));
}
