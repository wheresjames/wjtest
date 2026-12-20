// Running › an Android device on a computer (running/device/<serial>): its screen, live, from
// GET /host-devices/<serial>/screen (mobile/scrcpy.py: H.264 decoded here by WebCodecs), with
// Back, Home and Recents, touch by pointer and typing by keyboard for its holder; others watch.
// Its sound, for each viewer that turns it on (GET /host-devices/<serial>/audio: Opus).
// Its toolbar (rotate, volume, power, sound, a screenshot, stop) and its tabs beside the screen:
// Logcat (its log, live, or the emulator's own), Apps (and their permissions, and a debug
// build's own files), Details (what it is, its files for its holder), Elements (what's
// on the screen, highlighted on it), Crashes and, for its holder, Emulator (the emulator's
// controls) and Terminal (adb shell) (daemon/api/devices.py).
import { API, authHeaders, link, state, ticketed, wsUrl } from "./core.js";
import { api, esc, ORIGIN, toast, uploadTo } from "./helpers.js";
import { badge, guardBtn, holdBtn, warnTip } from "./screentools.js";
import { pageRoot } from "./runningtabs.js";
import { terminalAt } from "./activity.js";
import { menu } from "./hardware.js";
import { menuSep } from "./views.js";
import { browseFiles } from "./disks.js";

// Android key codes (KeyEvent) the bar and the keyboard send.
const KEYS = { back: 4, home: 3, recents: 187, enter: 66, del: 67, fdel: 112, left: 21, right: 22, up: 19, down: 20, tab: 61, esc: 111,
  volup: 24, voldown: 25, power: 26 };
const LOG_MAX = 5000;                                     // logcat's lines kept on the page
const LEVELS = [["V", "Verbose"], ["D", "Debug"], ["I", "Info"], ["W", "Warning"], ["E", "Error"]];
const BY_KEY = { Enter: "enter", Backspace: "del", Delete: "fdel", ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down", Tab: "tab", Escape: "back" };

// scrcpy's control messages (big-endian): a key (14 bytes), a touch (32), text.
const keyMsg = (action, code) => { const b = new DataView(new ArrayBuffer(14)); b.setUint8(0, 0); b.setUint8(1, action); b.setInt32(2, code); return b.buffer; };
function touchMsg(action, x, y, w, h) {
  const b = new DataView(new ArrayBuffer(32));
  b.setUint8(0, 2); b.setUint8(1, action);
  b.setBigInt64(2, -2n);                                  // a finger (not the mouse pointer)
  b.setInt32(10, x); b.setInt32(14, y); b.setUint16(18, w); b.setUint16(20, h);
  b.setUint16(22, action === 1 ? 0 : 0xffff);             // pressure: none on lifting
  return b.buffer;
}
function textMsg(s) {
  const t = new TextEncoder().encode(s).slice(0, 300);
  const b = new Uint8Array(5 + t.length);
  b[0] = 1; new DataView(b.buffer).setUint32(1, t.length); b.set(t, 5);
  return b.buffer;
}

// The codec string WebCodecs wants, from the SPS in a configuration packet (Annex B).
function avcCodec(cfg) {
  for (let i = 0; i + 4 < cfg.length; i++) {
    if (cfg[i] === 0 && cfg[i + 1] === 0 && cfg[i + 2] === 1 && (cfg[i + 3] & 0x1f) === 7) {
      const h = (n) => n.toString(16).padStart(2, "0");
      return `avc1.${h(cfg[i + 4])}${h(cfg[i + 5])}${h(cfg[i + 6])}`;
    }
  }
  return "avc1.42e01f";
}

// The Sound button: off until this viewer turns it on; a phone's speaker is silent meanwhile.
function soundBtn(phone) {
  const ok = "AudioDecoder" in window;
  const b = `<button type="button" class="btn" data-dvtool="sound" aria-pressed="false"${ok ? ' title="Play the device\'s sound here"'
    : ' disabled title="This browser can\'t decode the device\'s sound (it has no WebCodecs AudioDecoder)"'}>🔇 Sound</button>`;
  return phone && ok ? `<span class="btntip">${b}${warnTip("While its sound plays here, the phone's own speaker is silent.", "about its sound")}</span>` : b;
}

// The device's sound while its button is on (mobile/scrcpy.py: Opus, decoded here by
// WebCodecs): each piece scheduled right after the one before; the backlog dropped once it
// is more than LAG_MAX seconds behind the device.
const LAG_MAX = 0.4;
function deviceSound(url, btn) {
  let ws = null, dec = null, ctx = null, at = 0;
  const show = (on) => {
    btn.setAttribute("aria-pressed", String(on));
    btn.textContent = on ? "🔊 Sound" : "🔇 Sound";
    btn.title = on ? "Stop playing the device's sound here" : "Play the device's sound here";
  };
  const stop = () => {
    const w = ws;
    ws = null;
    w?.close();
    if (dec && dec.state !== "closed") dec.close();
    dec = null;
    ctx?.close().catch(() => {});
    ctx = null;
    show(false);
  };
  const play = (d) => {
    if (!ctx) { d.close(); return; }
    const buf = ctx.createBuffer(d.numberOfChannels, d.numberOfFrames, d.sampleRate);
    for (let c = 0; c < d.numberOfChannels; c++) d.copyTo(buf.getChannelData(c), { planeIndex: c, format: "f32-planar" });
    d.close();
    const now = ctx.currentTime;
    if (at < now || at - now > LAG_MAX) at = now + 0.05;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.start(at);
    at += buf.duration;
  };
  const start = async () => {
    ctx = new AudioContext({ latencyHint: "interactive" });     // made in the click, so it may play
    at = 0;
    const mine = ctx;
    show(true);
    let u;
    try { u = await wsUrl(url); } catch (e) { toast(e.message, true); stop(); return; }
    if (ctx !== mine) return;                                // turned off meanwhile
    const me = ws = new WebSocket(u);
    me.binaryType = "arraybuffer";
    me.onmessage = (ev) => {
      if (ws !== me) return;
      if (typeof ev.data === "string") {
        const m = JSON.parse(ev.data);
        if (m.type === "error") { toast(m.error, true); stop(); }
        return;
      }
      const d = new Uint8Array(ev.data), data = d.subarray(9);
      if (d[0] & 1) {                                        // OpusHead: (re)configured
        if (dec && dec.state !== "closed") dec.close();
        dec = new AudioDecoder({ output: play, error: (e) => { if (ws === me) { toast(`the device's sound: ${e.message}`, true); stop(); } } });
        dec.configure({ codec: "opus", sampleRate: 48000, numberOfChannels: data[9] || 2, description: data.slice() });
        return;
      }
      if (dec?.state !== "configured") return;
      dec.decode(new EncodedAudioChunk({ type: "key", timestamp: Number(new DataView(ev.data).getBigUint64(1)), data }));
    };
    me.onclose = () => { if (ws === me) stop(); };
  };
  return { toggle: () => (ctx ? stop() : start()), close: () => { if (ctx) stop(); } };
}

export async function viewDevice(serial) {
  const root = pageRoot();
  const where = state.where || state.info?.name || "this computer";
  if (!("VideoDecoder" in window)) {
    root.innerHTML = `<div class="panel empty">This browser can't decode the device's screen (it has no WebCodecs: a recent Chrome, Edge, Firefox or Safari has).</div>`;
    return;
  }
  const devs = await api("/host-devices").catch(() => null);
  const dev = (devs?.devices || []).find((d) => d.serial === serial)
    || (devs?.phones || []).find((d) => d.serial === serial || d.phone === serial);    // a phone joined here
  if (!dev) {
    root.innerHTML = `<div class="panel empty">No device ${esc(serial)} runs on ${esc(where)} now.</div>`;
    return;
  }
  const tool = (k, label, title, cls = "") => `<button type="button" class="btn ${cls}" data-dvtool="${k}" title="${esc(title)}">${label}</button>`;
  root.innerHTML = `<div class="devview"><div class="row hostbar"><span class="dot" id="dvdot"></span>
      <strong>${esc(dev.phone || dev.kept || dev.device || "android")}</strong> <span class="muted mono">${esc(dev.phone ? `${dev.model || dev.device} · ${dev.serial}` : serial)}</span> <span class="muted">on ${esc(where)}${dev.holder ? ` · ${esc(dev.mine ? "this user's" : dev.holder)}` : ""}</span>
      <span id="dvmode"></span><span class="spacer"></span>
      <span class="devtools">${dev.mine ? tool("rotate", "⟳ Rotate", "Turn the screen a quarter, clockwise (auto-rotation off)") +
        tool("voldown", "Vol −", "Volume down") + tool("volup", "Vol +", "Volume up") + tool("power", "⏻ Power", "The power button: the screen off, or on again") : ""}
        ${soundBtn(Boolean(dev.phone))}${tool("shot", "Screenshot", "Its screen as a PNG, downloaded")}
        ${!dev.mine || dev.phone ? "" : dev.kept ? guardBtn("Stop", { dvtool: "stop", title: "Stops the device: what runs on it ends; a kept device keeps what it saved." }, "danger")
          : holdBtn("Stop", { dvtool: "stop", title: "Stops the device: what runs on it ends, and what was installed or changed on it is gone." })}</span></div>
    <div class="devmain"><div class="devbody"><div class="devscr"><canvas id="dvscreen" tabindex="0" aria-label="The device's screen"></canvas><div class="devhl" hidden></div></div>
      <div class="devkeys" id="dvkeys" hidden>
        <button type="button" class="btn" data-dvkey="back" title="Back">◀</button>
        <button type="button" class="btn" data-dvkey="home" title="Home">●</button>
        <button type="button" class="btn" data-dvkey="recents" title="Recent apps">■</button></div>
      <p class="muted" id="dvnote">connecting…</p></div>
      <div class="devside"><nav class="ptabs sttabs devtabs" role="tablist"><button type="button" role="tab" data-dvtab="logcat" class="on">Logcat</button>
        <button type="button" role="tab" data-dvtab="apps">Apps</button><button type="button" role="tab" data-dvtab="elements">Elements</button>
        <button type="button" role="tab" data-dvtab="crashes">Crashes</button><button type="button" role="tab" data-dvtab="details">Details</button>${dev.mine && !dev.phone ? '<button type="button" role="tab" data-dvtab="emu">Emulator</button>' : ""}${dev.mine ? '<button type="button" role="tab" data-dvtab="term">Terminal</button>' : ""}</nav>
        <div class="devpane" data-dvpane="logcat"></div><div class="devpane" data-dvpane="apps" hidden></div>
        <div class="devpane" data-dvpane="elements" hidden></div><div class="devpane" data-dvpane="crashes" hidden></div>
        <div class="devpane" data-dvpane="details" hidden></div>
        ${dev.mine && !dev.phone ? '<div class="devpane" data-dvpane="emu" hidden></div>' : ""}
        ${dev.mine ? '<div class="devpane" data-dvpane="term" hidden><div class="devterm"></div><p class="muted asmall" data-term-note></p></div>' : ""}</div></div></div>`;
  const canvas = root.querySelector("#dvscreen"), dot = root.querySelector("#dvdot"), note = root.querySelector("#dvnote");
  const ctx2d = canvas.getContext("2d");
  let ws = null, dec = null, cfg = null, size = null, input = false, closed = false;
  const send = (m) => { if (input && ws?.readyState === 1) ws.send(m); };
  const status = (st, text) => { dot.className = `dot ${st}`; note.textContent = text || ""; note.hidden = !text; };

  const newDecoder = () => {
    dec?.close?.();
    dec = new VideoDecoder({
      output: (f) => {
        if (canvas.width !== f.displayWidth || canvas.height !== f.displayHeight) { canvas.width = f.displayWidth; canvas.height = f.displayHeight; }
        ctx2d.drawImage(f, 0, 0);
        f.close();
      },
      error: (e) => status("closed", `decoding: ${e.message}`),
    });
  };
  const open = async () => {
    status("", "connecting…");
    ws = new WebSocket(await wsUrl(`${state.base}/host-devices/${encodeURIComponent(serial)}/screen`));
    ws.binaryType = "arraybuffer";
    ws.onmessage = (ev) => {
      if (typeof ev.data === "string") {
        const m = JSON.parse(ev.data);
        if (m.type === "error") { status("closed", m.error); return; }
        if (m.type === "session") {
          size = { w: m.width, h: m.height };
          input = !!m.input;
          root.querySelector("#dvmode").innerHTML = input ? badge("input", "live") : badge("watching", "");
          root.querySelector("#dvkeys").hidden = !input;
          canvas.classList.toggle("input", input);
          status("connected", "");
        }
        return;
      }
      const d = new Uint8Array(ev.data), flags = d[0];
      const pts = Number(new DataView(ev.data).getBigUint64(1));
      const data = d.subarray(9);
      if (flags & 1) {                                      // SPS/PPS: (re)configured
        cfg = data.slice();
        newDecoder();
        dec.configure({ codec: avcCodec(cfg), optimizeForLatency: true });
        return;
      }
      if (!dec || dec.state !== "configured") return;
      const key = !!(flags & 2);
      let body = data;
      if (key && cfg) { body = new Uint8Array(cfg.length + data.length); body.set(cfg); body.set(data, cfg.length); }
      try { dec.decode(new EncodedVideoChunk({ type: key ? "key" : "delta", timestamp: pts, data: body })); } catch (_) { /* waits for a key frame */ }
    };
    ws.onclose = () => { if (!closed) status("closed", "the device's screen ended (it stopped, or the connection did)"); };
  };

  // Touch: the pointer's place in the stream's pixels (what the server maps to the screen).
  const at = (ev) => {
    const r = canvas.getBoundingClientRect();
    return [Math.round((ev.clientX - r.left) / r.width * size.w), Math.round((ev.clientY - r.top) / r.height * size.h)];
  };
  let down = false;
  canvas.addEventListener("pointerdown", (ev) => {
    if (!input || !size) return;
    canvas.focus();
    canvas.setPointerCapture(ev.pointerId);
    down = true;
    send(touchMsg(0, ...at(ev), size.w, size.h));
  });
  canvas.addEventListener("pointermove", (ev) => { if (down) send(touchMsg(2, ...at(ev), size.w, size.h)); });
  const up = (ev) => { if (!down) return; down = false; send(touchMsg(1, ...at(ev), size.w, size.h)); };
  canvas.addEventListener("pointerup", up);
  canvas.addEventListener("pointercancel", up);
  const press = (code) => { send(keyMsg(0, code)); send(keyMsg(1, code)); };
  canvas.addEventListener("keydown", (ev) => {
    if (!input || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (BY_KEY[ev.key]) { press(KEYS[BY_KEY[ev.key]]); ev.preventDefault(); }
    else if (ev.key.length === 1) { send(textMsg(ev.key)); ev.preventDefault(); }
  });
  canvas.addEventListener("paste", (ev) => { const t = ev.clipboardData?.getData("text"); if (t) send(textMsg(t)); });
  root.querySelector("#dvkeys").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-dvkey]");
    if (b) { press(KEYS[b.dataset.dvkey]); canvas.focus(); }
  });
  const base = `${state.base}/host-devices/${encodeURIComponent(serial)}`;
  const sound = deviceSound(`${base}/audio`, root.querySelector('[data-dvtool="sound"]'));
  root.querySelector(".devtools").addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-dvtool]");
    if (!b) return;
    const k = b.dataset.dvtool;
    if (["voldown", "volup", "power"].includes(k)) { press(KEYS[k]); return; }
    if (k === "sound") { sound.toggle(); return; }
    b.disabled = true;
    try {
      if (k === "rotate") {
        const r = await api(`${base}/rotate`, { method: "POST", local: true });
        if (r.shown !== r.rotation) toast(`Locked to ${r.rotation * 90}°: the app in front keeps its own orientation (a phone's home screen does); one that allows turning follows it`);
      }
      else if (k === "shot") {
        const a = document.createElement("a");
        a.href = await ticketed(`${API}${base}/screenshot?t=${Date.now()}`);
        a.download = `${serial}-${new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19)}.png`;
        document.body.appendChild(a); a.click(); a.remove();
      } else if (k === "stop") {
        await api(`DELETE ${base}`, { local: true });
        toast(`${serial} stopped`);
        location.hash = link("running");
      }
    } catch (e) { toast(e.message, true); } finally { b.disabled = false; }
  });
  root.querySelector(".devtabs").addEventListener("click", (ev) => {
    const t = ev.target.closest("[data-dvtab]");
    if (!t) return;
    root.querySelectorAll("[data-dvtab]").forEach((x) => x.classList.toggle("on", x === t));
    root.querySelectorAll("[data-dvpane]").forEach((x) => { x.hidden = x.dataset.dvpane !== t.dataset.dvtab; });
    if (t.dataset.dvtab === "apps") apps.load();
    if (t.dataset.dvtab !== "elements") els.hide();
    if (t.dataset.dvtab === "elements") els.load();
    if (t.dataset.dvtab === "crashes") crashes.load();
    if (t.dataset.dvtab === "details") details.load();
    if (t.dataset.dvtab === "emu") emu.load();
    if (t.dataset.dvtab === "term") {
      const note = root.querySelector("[data-term-note]");
      if (term && termEnded) { term.then((x) => x.close()); term = null; }
      if (!term) {
        termEnded = false;
        note.textContent = "A shell on the device (adb shell), as Android's shell user.";
        term = terminalAt(`/host-devices/${encodeURIComponent(serial)}/terminal`, root.querySelector(".devterm"),
          (st) => { if (st === "closed") { termEnded = true; note.textContent = "The shell ended. Open the tab again for another."; } });
      }
      term.then((x) => x.focus());
    }
  });
  let term = null, termEnded = false;
  const name = dev.phone || dev.kept || dev.device || serial;
  const files = deviceFiles(serial, name, Boolean(dev.phone));
  const apps = appsPane(root.querySelector('[data-dvpane="apps"]'), base, dev.mine, serial, files);
  const details = detailsPane(root.querySelector('[data-dvpane="details"]'), base, dev.mine ? files : null);
  const log = logcatPane(root.querySelector('[data-dvpane="logcat"]'), base, apps, Boolean(dev.phone));
  // A tap where an element is (its centre, as a fraction of the screen): the holder's.
  const tapAt = (fx, fy) => {
    if (!size || !input) return;
    const x = Math.round(fx * size.w), y = Math.round(fy * size.h);
    send(touchMsg(0, x, y, size.w, size.h));
    setTimeout(() => send(touchMsg(1, x, y, size.w, size.h)), 60);
  };
  const els = elementsPane(root.querySelector('[data-dvpane="elements"]'), base, root.querySelector(".devhl"), dev.mine ? tapAt : null);
  // Counts on the tabs: the apps installed, the crashes (red while there are any).
  const count = (tab, n, bad = false) => {
    const t = root.querySelector(`[data-dvtab="${tab}"]`);
    t.querySelector(".devcount")?.remove();
    if (n) t.insertAdjacentHTML("beforeend", ` <span class="devcount${bad ? " bad" : ""}">${n}</span>`);
  };
  const crashes = crashesPane(root.querySelector('[data-dvpane="crashes"]'), base, (n) => count("crashes", n, true));
  const listed = apps.onList;
  apps.onList = (l) => { listed?.(l); count("apps", l.length); };
  api(`${base}/crashes`, { local: true, quiet: true }).then((cs) => count("crashes", cs.length, true), () => {});
  const emu = dev.mine && !dev.phone ? emulatorPane(root.querySelector('[data-dvpane="emu"]'), base, serial, apps) : null;
  state.cleanup.push(() => { closed = true; ws?.close(); dec?.close?.(); log.close(); sound.close(); });
  await open();
}

// Logcat: the device's log, live (one WebSocket; another when the app filter changes), its lines
// kept here and filtered by level and text as they're shown; crashes marked.
function logcatPane(el, base, apps, phone = false) {
  el.innerHTML = `<div class="devbar">
      <div class="seg"${phone ? " hidden" : ""} role="radiogroup" title="Android's log (logcat), or the emulator program's own output on the computer">
        <label><input type="radio" name="lgsrc" data-lg="src" value="logcat" checked>Android</label><label><input type="radio" name="lgsrc" data-lg="src" value="emulator">Emulator</label></div>
      <select data-lg="uid" class="devlgapp" title="One app's lines only (by its uid: a restart keeps it)"><option value="">All apps</option></select>
      <select data-lg="level" title="The lowest level shown">${LEVELS.map(([v, l]) => `<option value="${v}"${v === "V" ? " selected" : ""}>${l}</option>`).join("")}</select>
      <input data-lg="find" class="text devfind" type="search" placeholder="Filter lines" aria-label="Filter">
      <span class="spacer"></span>
      <span class="devlive" data-lg="state"><span class="dot"></span><span data-lg="statetext">connecting</span></span>
      <button type="button" data-lg="pause" aria-pressed="false" title="Hold new lines back; they're shown when it's pressed again">Pause</button>
      <button type="button" data-lg="clear" title="Empty the lines shown here (the device keeps its log)">Clear</button></div>
    <pre class="log devlog" data-lg="out"></pre>`;
  const out = el.querySelector('[data-lg="out"]');
  const q = (k) => el.querySelector(`[data-lg="${k}"]`);
  const src = () => el.querySelector('[data-lg="src"]:checked').value;
  let lines = [], ws = null, closed = false, held = [], paused = false, tries = 0, retry = null;
  // Its state in the bar: live, paused (and what came meanwhile), reconnecting, ended.
  const say = (cls, text) => { q("state").className = `devlive ${cls}`; q("statetext").textContent = text; };
  const rank = (lv) => "VDIWEF".indexOf(lv);
  // logcat's threadtime lines ("12-17 20:18:50.646  4049  4049 I Tag: ..."), the emulator's ("WARNING | ...").
  const EMU = { VERBOSE: "V", DEBUG: "D", INFO: "I", WARNING: "W", ERROR: "E", FATAL: "F" };
  const levelOf = (l) => (/^\S+\s+\S+\s+\d+\s+\d+\s+([VDIWEF])\s/.exec(l) || [])[1]
    || EMU[(/^(?:emulator: )?(VERBOSE|DEBUG|INFO|WARNING|ERROR|FATAL)\b\s*[|:]/.exec(l) || [])[1]] || "";
  const crash = (l) => /\bE AndroidRuntime\b|FATAL EXCEPTION|\bF DEBUG\b/.test(l);
  const shown = (l) => {
    const lv = levelOf(l), f = q("find").value.trim().toLowerCase();
    return (!lv || rank(lv) >= rank(q("level").value)) && (!f || l.toLowerCase().includes(f));
  };
  const lineHtml = (l) => { const lv = levelOf(l); return `<span class="lg${lv}${crash(l) ? " lgcrash" : ""}">${esc(l)}</span>\n`; };
  const redraw = () => { out.innerHTML = lines.filter(shown).map(lineHtml).join(""); out.scrollTop = out.scrollHeight; };
  const add = (batch) => {
    lines.push(...batch);
    if (lines.length > LOG_MAX) lines = lines.slice(-LOG_MAX);
    const end = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
    out.insertAdjacentHTML("beforeend", batch.filter(shown).map(lineHtml).join(""));
    while (out.childElementCount > LOG_MAX) out.firstElementChild.remove();
    if (end) out.scrollTop = out.scrollHeight;
  };
  // A connection that drops is made again (the last lines again, so the view starts over), up to
  // five times in a row; the log's own end (the device stopped) isn't.
  const connect = async (again = false) => {
    clearTimeout(retry);
    if (!again) tries = 0;
    if (ws) { const old = ws; ws = null; old.close(); }
    lines = []; held = []; out.innerHTML = "";
    const uid = q("uid").value, emu = src() === "emulator";
    q("uid").hidden = emu;
    say("", again ? "reconnecting" : "connecting");
    let ended = false;
    const me = ws = new WebSocket(await wsUrl(emu ? `${base}/emulator-log` : `${base}/logcat${uid ? `?uid=${uid}` : ""}`));
    me.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.lines) {
        tries = 0;
        if (paused) { held.push(...m.lines); say("paused", `paused · ${held.length} new`); } else { add(m.lines); say("on", "live"); }
      }
      if (m.ended) { ended = true; say("off", "ended: the device stopped?"); }
    };
    me.onclose = () => {
      if (closed || ws !== me || ended) return;
      if (tries >= 5) { say("off", "disconnected"); return; }
      tries += 1;
      say("", "reconnecting");
      retry = setTimeout(() => connect(true), 1500 * tries);
    };
  };
  q("uid").addEventListener("change", () => connect());
  el.querySelectorAll('[data-lg="src"]').forEach((r) => r.addEventListener("change", () => connect()));
  q("level").addEventListener("change", redraw);
  q("find").addEventListener("input", redraw);
  q("pause").addEventListener("click", () => {
    paused = !paused;
    q("pause").setAttribute("aria-pressed", String(paused));
    q("pause").textContent = paused ? "Resume" : "Pause";
    if (paused) say("paused", "paused");
    else { if (held.length) add(held); held = []; say("on", "live"); }
  });
  q("clear").addEventListener("click", () => { lines = []; held = []; out.innerHTML = ""; });
  // The app filter's choices: the device's apps, once they're known.
  apps.onList = (list) => {
    const cur = q("uid").value;
    q("uid").innerHTML = `<option value="">All apps</option>${list.filter((a) => a.uid).map((a) => `<option value="${a.uid}"${a.uid === cur ? " selected" : ""}>${esc(a.package)}</option>`).join("")}`;
  };
  apps.load();
  connect();
  return { close: () => { closed = true; clearTimeout(retry); ws?.close(); } };
}

// Apps: the apps installed on the device (not the system's), each launched, stopped, cleared or
// uninstalled by its holder; an APK dropped or picked installs one.
function appsPane(el, base, mine, serial, files) {
  const self = { onList: null, list: [], loading: null, open: "", perms: null };
  const permsHtml = (list) => (list.length ? `<div class="devpermhead muted asmall">${list.filter((p) => p.granted).length} of ${list.length} granted${mine ? "" : " (its holder changes them)"}</div>
      <div class="devpermgrid">${list.map((p) => `<label class="switch devperm" title="${esc(p.name)}"><input type="checkbox" data-perm="${esc(p.name)}"${p.granted ? " checked" : ""}${mine ? "" : " disabled"}><span class="track"></span>
      <span class="mono">${esc(p.name.replace(/^android\.permission\./, ""))}</span></label>`).join("")}</div>`
    : '<span class="muted asmall">It asks for no runtime permissions (the ones a person grants).</span>');
  const draw = (msg = "") => {
    const row = (a) => `<div class="lrow devapp"><div class="lname"><strong class="mono">${esc(a.package).replace(/\./g, ".<wbr>")}</strong>
        <span class="devappmeta">${a.version ? `<span class="badge" title="${esc(a.version)}">${esc(a.version)}</span>` : ""}${a.running ? badge("running", "live") : ""}
        <button type="button" class="devdisc" data-perms="${esc(a.package)}" aria-expanded="${self.open === a.package}">Permissions <span aria-hidden="true">${self.open === a.package ? "▴" : "▾"}</span></button></span></div>
      ${self.open === a.package ? `<div class="devperms" data-permsof="${esc(a.package)}">${self.perms ? permsHtml(self.perms) : '<span class="muted asmall">asking the device…</span>'}</div>` : ""}
      ${mine ? `<div class="lact">${menu([
        ...[["launch", "Launch", "Start its launcher activity"], ["stop", "Stop", "Force-stop it"]]
          .map(([k, l, t]) => `<button type="button" data-app="${esc(a.package)}" data-act="${k}" title="${esc(t)}">${l}</button>`),
        `<button type="button" data-appfiles="${esc(a.package)}" title="Its own folder, read as the app (a debug build's)">Files</button>`,
        menuSep,
        ...[["clear", "Clear data", "Removes its data and cache, as on a new install."], ["uninstall", "Uninstall", "Removes it and its data from the device."]]
          .map(([k, l, t]) => holdBtn(l, { app: a.package, act: k, title: t }))])}</div>` : ""}</div>`;
    el.innerHTML = `${mine ? `<div class="devdrop" data-drop="1"><svg class="emuico" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 10.5V2M4.8 5.2 8 2l3.2 3.2M2 10.5v2a1.5 1.5 0 0 0 1.5 1.5h9a1.5 1.5 0 0 0 1.5-1.5v-2"/></svg>
        <span><strong>Drop an APK here</strong> <span class="muted">to install it, replacing the same app, its permissions granted</span></span><span class="spacer"></span>
        <span class="muted asmall" data-up></span><label class="devbrowse">Browse…<input type="file" accept=".apk" hidden data-pick="1"></label></div>` : ""}
      <div class="devbar"><span class="muted asmall">${self.list.length} app${self.list.length === 1 ? "" : "s"} installed · the system's aren't listed</span><span class="spacer"></span>
        <button type="button" data-reload="1">Refresh</button></div>
      ${msg ? `<p class="asmall">${msg}</p>` : ""}
      ${self.list.length ? `<div class="panel list">${self.list.map(row).join("")}</div>`
        : `<div class="panel devempty"><strong>No apps installed</strong><p class="muted asmall">Only the system's are on the device.${mine ? " Drop an APK above, or use Start's Android app." : ""}</p></div>`}`;
  };
  self.load = async () => {
    self.loading ||= api(`${base}/apps`, { local: true }).then((l) => { self.list = l; self.onList?.(l); draw(); },
      (e) => { el.innerHTML = `<p class="bad asmall">${esc(e.message)}</p>`; }).finally(() => { self.loading = null; });
    return self.loading;
  };
  const install = async (file) => {
    if (!file) return;
    const up = el.querySelector("[data-up]");
    if (!/\.apk$/i.test(file.name)) { toast(`${file.name}: an .apk file`, true); return; }
    up.textContent = `sending ${file.name}…`;
    try {
      const r = await fetch(`${API}${state.base}/uploads?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file, credentials: "same-origin",
        headers: { ...authHeaders(), "Content-Type": "application/octet-stream", "X-Wjtest-Origin": ORIGIN } });
      if (!r.ok) throw new Error((await r.text()) || r.statusText);
      up.textContent = `installing ${file.name}…`;
      const x = await api(`${base}/apps`, { method: "POST", body: { upload: (await r.json()).id }, local: true });
      toast(`${x.package || file.name} installed on ${serial}`);
      await self.load();
    } catch (e) { up.textContent = ""; toast(e.message, true); }
  };
  const loadPerms = async (pkg) => {
    self.perms = null; draw();
    try { self.perms = await api(`${base}/apps/${encodeURIComponent(pkg)}/permissions`, { local: true }); } catch (e) { toast(e.message, true); self.open = ""; }
    draw();
  };
  el.addEventListener("change", async (ev) => {
    const c = ev.target.closest("[data-perm]");
    if (!c) return;
    const pkg = c.closest("[data-permsof]").dataset.permsof;
    c.disabled = true;
    try {
      self.perms = await api(`${base}/apps/${encodeURIComponent(pkg)}/permissions`, { method: "POST", local: true, body: { name: c.dataset.perm, granted: c.checked } });
      toast(`${pkg}: ${c.dataset.perm.replace(/^android\.permission\./, "")} ${c.checked ? "granted" : "revoked"}`);
    } catch (e) { toast(e.message, true); c.checked = !c.checked; }
    draw();
  });
  el.addEventListener("click", async (ev) => {
    if (ev.target.closest("[data-reload]")) { self.load(); return; }
    const pb = ev.target.closest("[data-perms]");
    if (pb) { self.open = self.open === pb.dataset.perms ? "" : pb.dataset.perms; if (self.open) loadPerms(self.open); else draw(); return; }
    const fb = ev.target.closest("[data-appfiles]");
    if (fb) { fb.closest(".menu")?.classList.remove("open"); files(fb.dataset.appfiles); return; }
    const b = ev.target.closest("[data-act]");
    if (!b) return;
    const { app, act } = b.dataset;
    b.closest(".menu")?.classList.remove("open");
    b.disabled = true;
    try {
      await api(`${base}/apps/${encodeURIComponent(app)}/${act}`, { method: "POST", local: true });
      toast(`${app}: ${{ launch: "started", stop: "stopped", clear: "data cleared", uninstall: "uninstalled" }[act]}`);
      await self.load();
      // A launched app's process can come a moment after its activity starts: asked again.
      if (act === "launch") setTimeout(() => { if (el.isConnected) self.load(); }, 2500);
    } catch (e) { toast(e.message, true); b.disabled = false; }
  });
  el.addEventListener("change", (ev) => { if (ev.target.dataset.pick) install(ev.target.files[0]); });
  el.addEventListener("dragover", (ev) => { if (ev.target.closest("[data-drop]")) { ev.preventDefault(); ev.target.closest("[data-drop]").classList.add("over"); } });
  el.addEventListener("dragleave", (ev) => ev.target.closest("[data-drop]")?.classList.remove("over"));
  el.addEventListener("drop", (ev) => { const d = ev.target.closest("[data-drop]"); if (!d) return; ev.preventDefault(); d.classList.remove("over"); install(ev.dataTransfer.files[0]); });
  draw('<span class="muted">asking the device…</span>');
  return self;
}


// Elements: what's on the screen now (the UI tree, as wjtest android elements reads it), each
// highlighted on the screen when pointed at; the holder taps one with Tap.
function elementsPane(el, base, hl, tap) {
  let data = null, pinned = -1;
  el.innerHTML = `<div class="devbar"><button type="button" data-el="load" title="Read the screen's UI tree again (about 3 seconds)">Refresh</button>
      <label class="muted asmall" title="Every node of the tree, not only those with a name, an id or a use"><input type="checkbox" data-el="all"> All nodes</label>
      <input data-el="find" class="text devfind" type="search" placeholder="Filter: name, id or class" aria-label="Filter"><span class="spacer"></span><span class="muted asmall" data-el="count"></span></div>
    <div class="panel list devels" data-el="list"><div class="lrow muted">asking the device…</div></div>`;
  const q = (k) => el.querySelector(`[data-el="${k}"]`);
  const show = (i) => {
    const e = data?.elements[i];
    if (!e || !data.size[0]) { hl.hidden = true; return; }
    const [w, h] = data.size, [x, y, ew, eh] = e.rect;
    Object.assign(hl.style, { left: `${(100 * x) / w}%`, top: `${(100 * y) / h}%`, width: `${(100 * ew) / w}%`, height: `${(100 * eh) / h}%` });
    hl.hidden = false;
  };
  const draw = () => {
    const f = q("find").value.trim().toLowerCase();
    const rows = (data?.elements || []).map((e, i) => [e, i]).filter(([e]) => !f || [e.name, e.id, e.class].some((v) => (v || "").toLowerCase().includes(f)));
    q("count").textContent = data ? `${rows.length} of ${data.elements.length}` : "";
    q("list").innerHTML = rows.map(([e, i]) => `<div class="lrow devel${i === pinned ? " on" : ""}" data-i="${i}" tabindex="0">
        <div class="lname">${e.name ? `<strong>${esc(e.name)}</strong>` : '<span class="noname">(no name)</span>'} ${e.id ? `<span class="mono asmall">#${esc(e.id)}</span>` : ""}
          <span class="muted asmall">${esc(e.class)}</span> ${e.states.map((x) => `<span class="badge${x === "covered" ? " warn" : ""}">${esc(x)}</span>`).join(" ")}</div>
        <span class="muted asmall mono">${e.center.join(", ")}</span>${tap ? `<button type="button" class="btn" data-tap="${i}" title="Tap its centre">Tap</button>` : ""}</div>`).join("")
      || '<div class="lrow muted">Nothing on the screen with a name, an id or a use: All nodes shows every one.</div>';
  };
  const load = async () => {
    q("load").disabled = true;
    try { data = await api(`${base}/elements${q("all").checked ? "?all=1" : ""}`, { local: true }); pinned = -1; hl.hidden = true; draw(); }
    catch (e) { q("list").innerHTML = `<div class="lrow bad">${esc(e.message)}</div>`; } finally { q("load").disabled = false; }
  };
  q("load").addEventListener("click", load);
  q("all").addEventListener("change", load);
  q("find").addEventListener("input", draw);
  q("list").addEventListener("pointerover", (ev) => { const r = ev.target.closest("[data-i]"); if (r) show(+r.dataset.i); });
  q("list").addEventListener("pointerleave", () => show(pinned));
  q("list").addEventListener("click", (ev) => {
    const t = ev.target.closest("[data-tap]");
    if (t) {
      const e = data.elements[+t.dataset.tap];
      tap(e.center[0] / data.size[0], e.center[1] / data.size[1]);
      setTimeout(load, 1200);                 // what's on the screen after it
      return;
    }
    const r = ev.target.closest("[data-i]");
    if (r) { pinned = pinned === +r.dataset.i ? -1 : +r.dataset.i; draw(); show(pinned); }
  });
  return { load: () => (data ? null : load()), hide: () => { hl.hidden = true; } };
}

// Crashes: the apps' crashes in the device's crash log, newest first, each with its stack and why
// Android says its app's last process ended.
function crashesPane(el, base, onCount) {
  el.innerHTML = `<div class="devbar"><span class="spacer"></span>
      <button type="button" data-cr="load">Refresh</button></div><div data-cr="list"></div>`;
  const list = el.querySelector('[data-cr="list"]');
  const load = async () => {
    list.innerHTML = '<p class="muted asmall">asking the device…</p>';
    try {
      const cs = await api(`${base}/crashes`, { local: true });
      onCount?.(cs.length);
      list.innerHTML = cs.map((c) => `<details class="panel devcrash"><summary><span class="muted mono asmall">${esc(c.time)}</span>
          <strong class="mono">${esc(c.package)}</strong> ${badge(c.native ? "native" : "java", "bad")}
          <span class="devcrashtitle">${esc(c.title || "(no exception line)")}</span>${c.exit_reason ? `<span class="muted asmall"> · ${esc(c.exit_reason)}</span>` : ""}</summary>
        <pre class="log">${esc(c.lines.join("\n"))}</pre></details>`).join("")
        || '<div class="panel devempty">No crashes.</div>';
    } catch (e) { list.innerHTML = `<p class="bad asmall">${esc(e.message)}</p>`; }
  };
  el.querySelector('[data-cr="load"]').addEventListener("click", load);
  let done = false;
  return { load: () => { if (!done) { done = true; load(); } }, refresh: load };
}

// The device's files in the file browser (disks.js), read-only: its own (an emulator's as root,
// a phone's as Android's shell user, from shared storage), or one app's own folder (app: its
// package; Android opens it for a debug build only).
export function deviceFiles(serial, name, phone) {
  return (app = "") => {
    const at = `/host-devices/${encodeURIComponent(serial)}/files`;
    const q = (path) => new URLSearchParams({ path, ...(app ? { app } : {}) }).toString();
    const change = async (what, body) => (await api(`${at}/${what}`, { method: "POST", body: { ...body, ...(app ? { app } : {}) } })).path;
    // Its holder's changes: a file sent goes to this computer's uploads first (POST /uploads), then onto the device.
    // A file sent once: kept on that computer while the device refuses it (there already), so
    // its replace takes the same one.
    const sent = new WeakMap();
    const write = {
      upload: async (folder, file, replace, progress, signal) => {
        if (!sent.has(file)) sent.set(file, (await uploadTo(state.base, file, progress, signal)).id);
        const upload = sent.get(file);
        // While a big one is put on the device (4 MiB: what the daemon follows): how much is there, each second.
        const ask = file.size >= 4 * 1024 * 1024 ? setInterval(() => api(`${at}/copying?${new URLSearchParams({ upload })}`, { quiet: true })
          .then((c) => c.size && progress(Math.min(99, Math.round((100 * c.done) / c.size)), true)).catch(() => {}), 1000) : 0;
        try {
          const path = await change("upload", { path: folder, upload, replace });
          sent.delete(file);
          return path;
        } finally {
          clearInterval(ask);
        }
      },
      mkdir: (path) => change("mkdir", { path }),
      rename: (path, to) => change("rename", { path, to }),
      move: (path, to) => change("move", { path, to }),
      remove: (path) => change("delete", { path }),
    };
    browseFiles(app ? `Files of ${app} on ${name}` : `Files of ${name}`,
      { ls: (path) => `${at}/ls?${q(path)}`, cat: (path) => `${at}/cat?${q(path)}`, zip: (path) => `${at}/zip?${q(path)}`,
        zipSome: (path, names) => `${at}/zip?${q(path)}&${names.map((n) => `name=${encodeURIComponent(n)}`).join("&")}`,
        start: app ? "/" : "/sdcard", reading: "Reading the folder…", write },
      app ? "Read as the app itself: its own folder." : phone ? "Read as Android's shell user: /data and apps' own folders are closed."
        : "Read as root.");
  };
}

// Details: what the device is and how it is now (Android, hardware, display, battery, network),
// and, for its holder, its files.
function detailsPane(el, base, files) {
  el.innerHTML = `<div class="devbar">${files ? '<button type="button" data-dt="files">Browse files</button>' : ""}<span class="spacer"></span>
      <button type="button" data-dt="load">Refresh</button></div><div data-dt="list"></div>`;
  const list = el.querySelector('[data-dt="list"]');
  const load = async () => {
    list.innerHTML = '<p class="muted asmall">asking the device…</p>';
    try {
      const d = await api(`${base}/details`, { local: true });
      list.innerHTML = `<div class="devdetails">${d.sections.map((s) => `<section class="panel"><h4>${esc(s.title)}</h4><dl>${
        s.rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></section>`).join("")}</div>`;
    } catch (e) { list.innerHTML = `<p class="bad asmall">${esc(e.message)}</p>`; }
  };
  el.querySelector('[data-dt="load"]').addEventListener("click", load);
  el.querySelector('[data-dt="files"]')?.addEventListener("click", () => files());
  let done = false;
  return { load: () => { if (!done) { done = true; load(); } } };
}

// Emulator: the emulator's own controls (its console, adb emu) and the settings a test changes
// live, as cards: location, battery, network, display, an app's language, links, phone, a
// fingerprint, a recording of the screen, snapshots (saved on a kept device only).
const EICO = {
  location: '<path d="M8 15s5-4.6 5-8.5A5 5 0 0 0 3 6.5C3 10.4 8 15 8 15z"/><circle cx="8" cy="6.5" r="1.8"/>',
  battery: '<rect x="1.5" y="4.5" width="11.5" height="7" rx="1.5"/><path d="M14.5 7v2"/>',
  network: '<path d="M1.5 6a9.5 9.5 0 0 1 13 0M3.8 8.6a6.2 6.2 0 0 1 8.4 0M6.1 11.1a2.8 2.8 0 0 1 3.8 0"/><circle cx="8" cy="13.3" r=".6"/>',
  display: '<rect x="1.5" y="2.5" width="13" height="9" rx="1.5"/><path d="M5.5 14.5h5M8 11.5v3"/>',
  language: '<circle cx="8" cy="8" r="6.5"/><path d="M1.5 8h13M8 1.5c2 2.2 2.6 4.3 2.6 6.5S10 12.3 8 14.5M8 1.5C6 3.7 5.4 5.8 5.4 8S6 12.3 8 14.5"/>',
  link: '<path d="M6.5 9.5l3-3M7 4.5l1.2-1.2a2.8 2.8 0 0 1 4 4L11 8.5M9 11.5l-1.2 1.2a2.8 2.8 0 0 1-4-4L5 7.5"/>',
  phone: '<path d="M3 1.8h2.6l1.2 3-1.6 1a8 8 0 0 0 4 4l1-1.6 3 1.2V12a2 2 0 0 1-2 2A10.5 10.5 0 0 1 1 3.8a2 2 0 0 1 2-2z"/>',
  finger: '<path d="M4 6.5a4 4 0 0 1 8 0v2M6 13.8c.9-1.6 1.3-3.4 1.3-5.3M8 6.5a1 1 0 0 1 1 1c0 2.3-.4 4.4-1.3 6.3M10.6 13c.3-1 .4-2.3.4-3.2M3.3 9.7c.6-.9.7-1.9.7-3.2"/>',
  record: '<circle cx="8" cy="8" r="6.5"/><circle cx="8" cy="8" r="3" fill="currentColor"/>',
  snapshot: '<rect x="1.5" y="4" width="13" height="9.5" rx="1.5"/><path d="M5.5 4l1-2h3l1 2"/><circle cx="8" cy="8.8" r="2.4"/>',
};
const eico = (k) => `<svg class="emuico" viewBox="0 0 16 16" aria-hidden="true">${EICO[k]}</svg>`;
const PLACES = [["37.4220, -122.0841", "Mountain View"], ["40.7580, -73.9855", "New York"], ["51.5072, -0.1276", "London"],
  ["48.8584, 2.2945", "Paris"], ["35.6586, 139.7454", "Tokyo"], ["-33.8568, 151.2153", "Sydney"], ["-23.5614, -46.6559", "São Paulo"]];
const LANGS = [["en-US", "English (US)"], ["en-GB", "English (UK)"], ["fr", "French"], ["de", "German"], ["es", "Spanish"], ["pt-BR", "Portuguese (Brazil)"],
  ["it", "Italian"], ["ja", "Japanese"], ["ko", "Korean"], ["zh-CN", "Chinese (Simplified)"], ["hi", "Hindi"], ["ar", "Arabic (right to left)"], ["he", "Hebrew (right to left)"]];

function emulatorPane(el, base, serial, apps) {
  let st = null, recording = false;
  const act = async (action, value, okText) => {
    try {
      await api(`${base}/emulator`, { method: "POST", local: true, body: { action, value: String(value) } });
      if (okText) toast(okText);
      return true;
    } catch (e) { toast(e.message, true); return false; }
  };
  const opts = (list, cur) => list.map(([v, l]) => `<option value="${esc(v)}"${String(v) === String(cur) ? " selected" : ""}>${esc(l)}</option>`).join("");
  const sw = (k, label, on, sub = "") => `<label class="switch emusw"><input type="checkbox" data-emu="${k}"${on ? " checked" : ""}><span class="track"></span>
    <span><strong>${label}</strong>${sub ? `<small class="muted">${sub}</small>` : ""}</span></label>`;
  const seg = (k, list, cur) => `<div class="seg" role="radiogroup">${list.map(([v, l]) => `<label><input type="radio" name="emu-${k}" data-emu="${k}" value="${esc(v)}"${String(v) === String(cur) ? " checked" : ""}>${esc(l)}</label>`).join("")}</div>`;
  const fld = (label, body, cls = "") => `<label class="fld ${cls}"><span>${label}</span>${body}</label>`;
  const card = (k, title, hint, body, cls = "") => `<section class="emucard ${cls}"><header>${eico(k)}<div><h4>${title}</h4>${hint ? `<p>${hint}</p>` : ""}</div></header><div class="emubody">${body}</div></section>`;
  const fontKey = (v) => { const n = Number(v); return Number.isFinite(n) ? String(n) : "1"; };

  const draw = () => {
    const b = st.battery || {}, d = st.density || {}, lvl = b.level ?? 100;
    const pkgs = apps.list.map((a) => a.package);
    el.innerHTML = `<div class="emugrid">
      ${card("location", "Location", "The GPS position apps are given.", `
        <div class="emurow">${fld("Latitude", `<input class="text" data-emuv="lat" value="37.4220" inputmode="decimal" size="10">`)}
          ${fld("Longitude", `<input class="text" data-emuv="lon" value="-122.0841" inputmode="decimal" size="10">`)}</div>
        <div class="emurow">${fld("Place", `<select data-emuv="place"><option value="">Choose…</option>${opts(PLACES, "")}</select>`, "grow")}
          <button type="button" class="primary" data-go="location">Set location</button></div>`)}
      ${card("battery", "Battery", "Its level and power, as apps see them.", `
        <div class="emubatt"><div class="emugauge${lvl <= 15 ? " low" : ""}"><span style="width:${lvl}%"></span></div><strong data-emu-level>${lvl}%</strong>
          <input type="range" min="0" max="100" step="1" value="${lvl}" data-emu="battery" aria-label="Battery level"></div>
        ${sw("charging", "Charging", b.ac, "Plugged in")}`)}
      ${card("network", "Network", "The mobile network's speed and latency are the emulator's.", `
        <div class="emusws">${sw("airplane", "Airplane mode", st.airplane)}${sw("wifi", "Wi-Fi", st.wifi)}${sw("data", "Mobile data", st.data)}</div>
        <div class="emurow">${fld("Speed", `<select data-emu="speed">${opts([["full", "Full"], ["lte", "LTE"], ["hsdpa", "HSDPA"], ["umts", "3G (UMTS)"], ["edge", "EDGE"], ["gprs", "GPRS"], ["gsm", "GSM"]], "full")}</select>`, "grow")}
          ${fld("Latency", `<select data-emu="latency">${opts([["none", "None"], ["umts", "3G (UMTS)"], ["edge", "EDGE"], ["gprs", "GPRS"]], "none")}</select>`, "grow")}</div>`)}
      ${card("display", "Display", "Applied live, to every app.", `
        ${sw("night", "Dark theme", st.night)}
        ${fld("Font size", seg("font_scale", [["0.85", "S"], ["1", "Default"], ["1.15", "L"], ["1.3", "XL"], ["1.5", "1.5×"], ["2", "2×"]], fontKey(st.font_scale)))}
        ${fld("Density", `<select data-emu="density">${opts([["reset", `Its own (${d.physical || "?"} dpi)`], ...[240, 320, 360, 480, 560, 640].filter((v) => v !== d.physical).map((v) => [v, `${v} dpi`])], d.override || "reset")}</select>`)}`)}
      ${card("language", "An app's language", "One app's language, live (Android 13 and later). Empty: the system's.", pkgs.length ? `
        ${fld("App", `<select data-emuv="locpkg">${pkgs.map((p) => `<option>${esc(p)}</option>`).join("")}</select>`)}
        <div class="emurow">${fld("Language", `<input class="text" data-emuv="loctag" list="emu-langs" placeholder="fr, pt-BR, ar…"><datalist id="emu-langs">${opts(LANGS, "")}</datalist>`, "grow")}
          <button type="button" class="primary" data-go="app_locale">Apply</button></div>`
        : '<p class="muted asmall">No apps installed: install one on the Apps tab.</p>')}
      ${card("link", "Open a link", "A VIEW intent: the app that handles the URI opens.", `
        <div class="emurow">${fld("URI", `<input class="text" data-emuv="link" placeholder="https://… or myapp://path">`, "grow")}
          <button type="button" class="primary" data-go="link">Open</button></div>`)}
      ${card("phone", "Phone", "A call or a text message, from a number to the device.", `
        <div class="emurow">${fld("From", `<input class="text" data-emuv="number" value="5551234" inputmode="tel" size="12">`)}
          <button type="button" class="primary" data-go="call">Call</button><button type="button" data-go="hangup">Hang up</button></div>
        <div class="emurow">${fld("Message", `<input class="text" data-emuv="sms" placeholder="Hello from the test" maxlength="160">`, "grow")}
          <button type="button" data-go="sms">Send SMS</button></div>`)}
      ${card("finger", "Fingerprint", "A finger on the sensor: one enrolled in Settings › Security first.", `
        <div class="emurow">${fld("Finger", `<select data-emuv="finger">${opts([1, 2, 3, 4, 5].map((v) => [v, `Finger ${v}`]), 1)}</select>`)}
          <button type="button" class="primary" data-go="finger">Touch the sensor</button></div>`)}
      ${card("record", "Screen recording", "The screen as an MP4, downloaded when it ends.", `
        ${fld("Length", seg("rec", [[5, "5 s"], [10, "10 s"], [30, "30 s"], [60, "60 s"]], 10))}
        <div class="emurow"><button type="button" class="primary emurec" data-go="record"><span class="recdot"></span><span data-rec>Record</span></button></div>`)}
      ${card("snapshot", "Snapshots", st.kept ? `Saved with this kept device (${esc(st.kept)}).` : "This device runs read-only from its environment's snapshot: it loads one but saves none. Keep a device… on Physical makes one that does.", `
        <div class="emusnaps">${(st.snapshots || []).map((n) => `<div class="emusnap"><span class="mono">${esc(n)}</span><span class="spacer"></span>
          ${guardBtn("Load", { snap: n, sact: "snapshot_load", title: `Returns the device to ${n}: what changed since is gone.` })}
          ${st.kept && n !== "default_boot" ? holdBtn("Delete", { snap: n, sact: "snapshot_delete", title: `Deletes the snapshot ${n}.` }) : ""}</div>`).join("") || '<p class="muted asmall">None.</p>'}</div>
        ${st.kept ? `<div class="emurow">${fld("New snapshot", `<input class="text" data-emuv="snapname" placeholder="before-login" maxlength="64">`, "grow")}
          <button type="button" class="primary" data-go="snapshot_save">Save now</button></div>` : ""}`)}
      </div>`;
  };
  const v = (k) => el.querySelector(`[data-emuv="${k}"]`)?.value.trim() ?? "";
  const load = async () => {
    el.innerHTML = '<p class="muted asmall">asking the device…</p>';
    try { [st] = await Promise.all([api(`${base}/emulator`, { local: true }), apps.list.length ? null : apps.load()]); draw(); }
    catch (e) { el.innerHTML = `<p class="bad asmall">${esc(e.message)}</p>`; }
  };
  const record = async (b) => {
    if (recording) return;
    const secs = +(el.querySelector('[data-emu="rec"]:checked')?.value || 10), label = el.querySelector("[data-rec]");
    recording = true; b.disabled = true; b.classList.add("on");
    let left = secs;
    label.textContent = `Recording… ${left} s`;
    const tick = setInterval(() => { left -= 1; label.textContent = left > 0 ? `Recording… ${left} s` : "Saving…"; }, 1000);
    try {
      const r = await fetch(`${API}${base}/record`, { method: "POST", credentials: "same-origin", body: JSON.stringify({ seconds: secs }),
        headers: { ...authHeaders(), "Content-Type": "application/json", "X-Wjtest-Origin": ORIGIN } });
      if (!r.ok) throw new Error((await r.text()) || r.statusText);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await r.blob());
      a.download = `${serial}-${new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19)}.mp4`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
      toast("The recording is downloaded");
    } catch (e) { toast(e.message, true); } finally {
      clearInterval(tick); recording = false;
      if (b.isConnected) { b.disabled = false; b.classList.remove("on"); label.textContent = "Record"; }
    }
  };
  el.addEventListener("input", (ev) => {
    if (ev.target.dataset.emu !== "battery") return;
    const n = +ev.target.value;
    el.querySelector("[data-emu-level]").textContent = `${n}%`;
    const g = el.querySelector(".emugauge");
    g.firstElementChild.style.width = `${n}%`; g.classList.toggle("low", n <= 15);
  });
  el.addEventListener("change", async (ev) => {
    const t = ev.target;
    if (t.dataset.emuv === "place") {
      if (t.value) { const [la, lo] = t.value.split(","); el.querySelector('[data-emuv="lat"]').value = la.trim(); el.querySelector('[data-emuv="lon"]').value = lo.trim(); }
      return;
    }
    const k = t.dataset.emu;
    if (!k || k === "rec") return;
    const val = t.type === "checkbox" ? (t.checked ? "on" : "off") : t.value;
    const names = { charging: "Charging", airplane: "Airplane mode", wifi: "Wi-Fi", data: "Mobile data", night: "Dark theme" };
    const said = t.type === "checkbox" ? `${names[k]} ${t.checked ? "on" : "off"}`
      : { battery: `Battery at ${val}%`, speed: `Network speed: ${t.selectedOptions?.[0]?.text}`, latency: `Network latency: ${t.selectedOptions?.[0]?.text}`,
        font_scale: `Font size ×${val}`, density: val === "reset" ? "Density: the device's own" : `Density: ${val} dpi` }[k];
    t.disabled = true;
    const ok = await act(k, val, said);
    t.disabled = false;
    if (!ok && t.type === "checkbox") t.checked = !t.checked;
  });
  el.addEventListener("click", async (ev) => {
    const s = ev.target.closest("[data-sact]");
    if (s) { if (await act(s.dataset.sact, s.dataset.snap, `${s.dataset.snap}: ${s.dataset.sact === "snapshot_load" ? "loaded" : "deleted"}`)) load(); return; }
    const b = ev.target.closest("[data-go]");
    if (!b) return;
    const k = b.dataset.go;
    if (k === "record") { record(b); return; }
    const value = { location: `${v("lat")},${v("lon")}`, app_locale: `${v("locpkg")}|${v("loctag")}`, link: v("link"), call: v("number"), hangup: v("number"),
      sms: `${v("number")}|${v("sms")}`, finger: v("finger"), snapshot_save: v("snapname") }[k];
    const said = { location: `Location: ${v("lat")}, ${v("lon")}`, app_locale: `${v("locpkg")}: ${v("loctag") || "the system's language"}`, link: `Opened ${v("link")}`,
      call: `A call from ${v("number")}`, hangup: "Hung up", sms: `A text from ${v("number")}`, finger: "The sensor touched", snapshot_save: `Saved ${v("snapname")}` }[k];
    b.disabled = true;
    const ok = await act(k, value, said);
    b.disabled = false;
    if (ok && k === "snapshot_save") load();
  });
  let done = false;
  return { load: () => { if (!done) { done = true; load(); } } };
}
