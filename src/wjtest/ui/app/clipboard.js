// wjtest's web UI: Text between this computer's clipboard and a screen or terminal. (ui/app.js loads the modules.)
import { state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { btn } from "./screentools.js";
import { dialog } from "./workbench.js";

// ---- this computer's clipboard ---------------------------------------------------------------
// Chromium asks once whether a page may read the clipboard, and remembers it. The others have no
// such permission: they show a button at each read, so a paste key is better left to them.
let remembers = false;
navigator.permissions?.query({ name: "clipboard-read" }).then((p) => {
  const set = () => { remembers = p.state !== "denied" && !!navigator.clipboard?.readText; };
  set();
  p.onchange = set;
}, () => {});
const readText = async () => { try { return await navigator.clipboard.readText(); } catch (_) { return null; } };
const nl = (s) => String(s || "").replace(/\r\n?/g, "\n");
const area = (text, more = "") => `<textarea name="text" class="cliptext" rows="8" spellcheck="false" autocomplete="off" aria-label="Text" ${more}>${esc(text)}</textarea>`;
// Its text, or what's pasted into a box where the browser doesn't let the page read it; "" when
// there's none.
async function clipText(title, submit) {
  const got = await readText();
  if (got !== null) {
    if (!got) toast("The clipboard has no text", true);
    return nl(got);
  }
  return nl((await dialog(title, `<p class="muted">This browser doesn't let the page read the clipboard: paste the text here.</p>${area("")}`, { submit }))?.text);
}
// Onto it. After a wait the browser may want a click of its own: the text is shown, to copy there.
async function toClipboard(text, what) {
  try { await navigator.clipboard.writeText(text); toast(what); return; } catch (_) { /* shown instead */ }
  const f = await dialog("Copy", area(text, "readonly"), { submit: "Copy", onOpen: (d) => d.querySelector("textarea").select() });
  if (!f) return;
  try { await navigator.clipboard.writeText(text); toast(what); } catch (_) { toast("couldn't copy: select the text and copy it", true); }
}

// ---- typed into a screen (VNC) ---------------------------------------------------------------
// VNC servers take keys as keys, so a capital or a shifted symbol needs Shift held (a US
// keyboard's). QEMU plays each key event for 10 ms from a queue of limited length, and drops what
// doesn't fit: sent no faster than it plays them.
const SHIFTED = '~!@#$%^&*()_+{}|:"<>?';
const KEY_MS = 12;
const XK_Shift_L = 0xffe1, XK_Return = 0xff0d, XK_Tab = 0xff09;
// The characters a US keyboard hasn't, each once.
export const untypeable = (text) => [...new Set([...nl(text)].filter((ch) => !/^[\n\t\x20-\x7e]$/.test(ch)))];
let typing = null;
// Types text; true once all of it is. A long one shows how far it is, with Stop.
export async function typeInto(rfb, text) {
  if (typing) { toast("Text is still being typed", true); return false; }
  const chars = [...nl(text)];
  const me = typing = { stop: false };
  const over = () => { me.stop = true; };
  rfb.addEventListener("disconnect", over);
  let box = null;
  if (chars.length > 150) {
    box = document.createElement("div");
    box.className = "toast typing";
    box.innerHTML = `<span role="status">Typing <span data-n>0</span> / ${chars.length}</span> ${btn("Stop", { typestop: "1" })}`;
    box.querySelector("button").onclick = over;
    (document.fullscreenElement || document.body).appendChild(box);
  }
  const t0 = performance.now();
  let events = 0, n = 0;
  try {
    for (const ch of chars) {
      const wait = events * KEY_MS - (performance.now() - t0);
      if (wait > 0) await new Promise((ok) => setTimeout(ok, wait));
      if (me.stop) return false;
      const shift = (ch >= "A" && ch <= "Z") || SHIFTED.includes(ch);
      if (ch === "\n") rfb.sendKey(XK_Return, "Enter");
      else if (ch === "\t") rfb.sendKey(XK_Tab, "Tab");
      else {
        if (shift) rfb.sendKey(XK_Shift_L, "ShiftLeft", true);
        rfb.sendKey(ch.codePointAt(0), null);
        if (shift) rfb.sendKey(XK_Shift_L, "ShiftLeft", false);
      }
      events += shift ? 4 : 2;
      n += 1;
      if (box && n % 10 === 0) box.querySelector("[data-n]").textContent = n;
    }
    return true;
  } finally {
    typing = null;
    box?.remove();
    rfb.removeEventListener("disconnect", over);
  }
}
const badChars = (text) => {
  const bad = untypeable(text);
  return bad.length ? `Not on a US keyboard: ${bad.slice(0, 8).map((c) => (/[\p{C}\p{Z}]/u.test(c) ? `U+${c.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}` : c)).join(" ")}${bad.length > 8 ? ` and ${bad.length - 8} more` : ""}` : "";
};
// The clipboard, typed. Several lines (each end is Enter there), what can't be typed, and a
// clipboard the page may not read are shown first, to change or type.
async function typeClipboard(getRfb) {
  let text = await readText();
  if (text === "") { toast("The clipboard has no text", true); return; }
  const blocked = text === null;
  text = nl(text);
  if (blocked || text.includes("\n") || badChars(text)) {
    const f = await dialog("Type into the screen", `${blocked ? '<p class="muted">This browser doesn\'t let the page read the clipboard: paste the text here.</p>' : ""}
      ${area(text)}<p class="asmall" data-about role="status"></p>`, { submit: "Type", onOpen: (d) => {
      const t = d.querySelector("textarea"), about = d.querySelector("[data-about]"), ok = d.querySelector('button[value="ok"]');
      const look = () => {
        const bad = badChars(t.value), enters = (nl(t.value).match(/\n/g) || []).length;
        about.textContent = bad || (enters ? `Presses Enter ${enters === 1 ? "once" : `${enters} times`}` : "");
        about.classList.toggle("obad", !!bad);
        ok.disabled = !!bad || !t.value;
      };
      t.addEventListener("input", look);
      look();
    } });
    text = nl(f?.text);
    if (!text) return;
  }
  const rfb = getRfb();
  if (!rfb) { toast("The screen isn't connected here", true); return; }
  rfb.focus();
  if (await typeInto(rfb, text)) toast("typed into the screen");
}

// ---- a screen's clipboard menu ---------------------------------------------------------------
const ICON = '<svg viewBox="0 0 16 16"><path d="M5.5 3H4a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V4a1 1 0 0 0-1-1h-1.5"/><rect x="5.5" y="1.5" width="5" height="3" rx=".8"/><path d="M5.5 8h5M5.5 10.5h3"/></svg>';
// After bar (a screen's buttons). o: {input: whether the caller may type there, rfb(): the screen's
// connection now (none: no typing, a VM in its own window), path: its API path, for its desktop's
// clipboard (none: typing only), what: "VM"}.
export function clipMenu(bar, o) {
  if (!bar) return;
  const el = document.createElement("div");
  el.className = "menu left clipmenu";
  const items = [o.rfb && btn("Type clipboard", { clip: "type" }), o.rfb && o.path && "<hr>",
    o.path && btn(`Copy to ${o.what}`, { clip: "set" }), o.path && btn(`Copy from ${o.what}`, { clip: "get" }),
    o.path && '<span class="mnote" role="status" hidden></span>'].filter(Boolean).join("");
  el.innerHTML = `<button type="button" data-menu="1" aria-haspopup="menu" aria-label="clipboard"
    title="${o.input ? "Clipboard" : "Clipboard: for whoever has control of the screen"}"${o.input ? "" : " disabled"}>${ICON}</button><div class="menuitems">${items}</div>`;
  bar.insertAdjacentElement("afterend", el);
  const where = state.where, note = el.querySelector(".mnote"), copies = [...el.querySelectorAll('[data-clip="set"], [data-clip="get"]')];
  let asked = 0;
  const say = (t) => { note.textContent = t; note.hidden = !t; };
  const look = async () => {
    const n = ++asked;
    copies.forEach((b) => { b.disabled = true; });
    say("…");
    let s;
    try { s = await api(`${o.path}/clipboard`, { where, quiet: true }); } catch (e) { s = { ok: false, why: e.status === 404 ? "not offered by the wjtest there" : e.message }; }
    if (n !== asked) return;
    copies.forEach((b) => { b.disabled = !s.ok; });
    say(s.ok ? "" : `Copying: ${s.why}`);
  };
  el.addEventListener("click", async (ev) => {
    if (ev.target.closest("[data-menu]")) { if (o.path) look(); return; }
    const b = ev.target.closest("[data-clip]");
    if (!b || b.disabled) return;
    el.classList.remove("open");
    const menuBtn = el.querySelector("[data-menu]");
    menuBtn.disabled = true;
    try {
      if (b.dataset.clip === "type") await typeClipboard(o.rfb);
      else if (b.dataset.clip === "set") {
        const text = await clipText(`Copy to ${o.what}`, "Copy");
        if (!text) return;
        await api(`${o.path}/clipboard/set`, { method: "POST", body: { text }, where });
        toast(`copied to the ${o.what}'s clipboard`);
      } else {
        const { text } = await api(`${o.path}/clipboard/get`, { method: "POST", where });
        if (text) await toClipboard(text, `copied from the ${o.what}'s clipboard`);
        else toast(`The ${o.what}'s clipboard has no text`, true);
      }
    } catch (e) { toast(e.message, true); }
    finally { menuBtn.disabled = false; }
  });
}

// ---- terminals (xterm.js) --------------------------------------------------------------------
export const termCopy = async (term) => {
  if (term.hasSelection()) await toClipboard(term.getSelection(), "copied");
  else toast("Nothing is selected in the terminal", true);
  term.focus();
};
export const termPaste = async (term) => {
  const text = await clipText("Paste into the terminal", "Paste");
  if (text) term.paste(text);              // bracketed, where the shell asks for it
  term.focus();
};
// Ctrl+Shift+C copies, and so does Ctrl+C while there's a selection (else it's the interrupt);
// Ctrl+Shift+V and Shift+Insert paste. Ctrl+V is the program's. A Mac's own are Cmd+C and Cmd+V.
const MAC = /^Mac/.test(navigator.platform || "");
export function termKeys(term) {
  term.attachCustomKeyEventHandler((ev) => {
    if (ev.type !== "keydown" || ev.altKey || ev.metaKey) return true;
    const key = ev.key.toLowerCase();
    if (ev.ctrlKey && key === "c" && (ev.shiftKey || (!MAC && term.hasSelection()))) {
      ev.preventDefault();                 // Ctrl+Shift+C is the browser's inspector
      if (term.hasSelection()) termCopy(term).then(() => term.clearSelection());
      return false;
    }
    if (ev.shiftKey && ((ev.ctrlKey && key === "v") || (!ev.ctrlKey && key === "insert"))) {
      if (remembers) { ev.preventDefault(); termPaste(term); }
      return false;                        // else the browser's own paste, which xterm.js takes
    }
    return true;
  });
}
// A terminal's buttons.
export const termButtons = (cls = "") => btn("Copy", { termclip: "copy", title: "Copy the selection (Ctrl+Shift+C)" }, cls)
  + btn("Paste", { termclip: "paste", title: "Paste (Ctrl+Shift+V)" }, cls);
