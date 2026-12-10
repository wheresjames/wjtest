// wjtest's web UI: Syntax highlighting (CodeMirror, vendored). (ui/app.js loads the modules.)
import { cmReady, codeMirror, setCmReady } from "./blueprints.js";

// ---- syntax highlighting (CodeMirror, vendored): every <textarea data-code="<mode>"> becomes
// an editor (its value kept in the textarea, so forms read it as before), every
// <pre data-lang="<mode>"> is coloured. Done as they appear, pages and dialogs alike.
export function setCode(ta, text) {
  ta.value = text;
  if (ta._cm) ta._cm.setValue(text);
}
async function upgradeCode(root) {
  if (!root.querySelector("textarea[data-code]:not(.cmup), pre[data-lang]:not(.hl)")) return;
  if (cmReady) { upgradeWith(cmReady, root); return; }
  try { setCmReady(await codeMirror()); } catch (_) { return; }
  upgradeWith(cmReady, root);
}
// Synchronous once CodeMirror is loaded: run from the MutationObserver (a microtask, before the
// browser paints), the plain field is never seen.
function upgradeWith(CM, root) {
  const tas = [...root.querySelectorAll("textarea[data-code]:not(.cmup)")];
  const pres = [...root.querySelectorAll("pre[data-lang]:not(.hl)")];
  for (const pre of pres) {
    if (pre.classList.contains("hl")) continue;
    pre.classList.add("hl");
    const text = pre.textContent;
    pre.textContent = "";
    try { CM.runMode(text, pre.dataset.lang, pre); } catch (_) { pre.textContent = text; }
  }
  for (const ta of tas) {
    if (ta.classList.contains("cmup") || !ta.isConnected) continue;
    ta.classList.add("cmup");
    const rows = Number(ta.getAttribute("rows")) || 6;
    const plain = ta.dataset.code === "text/plain";
    const cm = CM.fromTextArea(ta, { mode: ta.dataset.code, lineNumbers: ta.dataset.lines !== "0" && rows > 4, indentUnit: 2, tabSize: 4,
      lineWrapping: plain || rows <= 4, readOnly: ta.readOnly, placeholder: ta.placeholder || "", viewportMargin: Infinity,
      // Escape still cancels the dialog it's in (CodeMirror would take the key for itself).
      extraKeys: { Esc: () => { const d = ta.closest("dialog"); if (d) d.close(); else return CM.Pass; } } });
    ta._cm = cm;
    cm.on("change", () => cm.save());
    cm.getWrapperElement().classList.add("cmfield");
    cm.setSize(null, rows <= 4 ? "auto" : `${Math.min(rows, 24) * 1.45 + 0.8}em`);
    // In a dialog, the first field is where typing goes (as the textarea was).
    const dlg = ta.closest("dialog");
    if (dlg && dlg.querySelector("textarea[data-code], input:not([type=hidden]):not([type=checkbox]):not([type=radio])") === ta) {
      cm.focus();
      cm.setCursor(cm.lineCount(), 0);
    }
  }
}
let codeQueued = false;
const CODE_SEL = "textarea[data-code]:not(.cmup), pre[data-lang]:not(.hl)";

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  new MutationObserver((records) => {
    // Only additions that are (or hold) a field or block to upgrade: not every log line a page appends.
    if (!records.some((r) => [...r.addedNodes].some((n) => n.nodeType === 1 && (n.matches(CODE_SEL) || n.querySelector(CODE_SEL))))) return;
    if (cmReady) { upgradeWith(cmReady, document.body); return; }
    if (codeQueued) return;
    codeQueued = true;
    upgradeCode(document.body).finally(() => { codeQueued = false; });
  }).observe(document.body, { childList: true, subtree: true });
  // Loaded early, while the first page is read, so the first editor needs no wait.
  (window.requestIdleCallback || ((f) => setTimeout(f, 300)))(() => codeMirror().then((CM) => {
    setCmReady(CM);
    upgradeWith(CM, document.body);
  }).catch(() => {}));
  // An editor that was hidden (a closed <details>) measures itself again when shown.
  document.addEventListener("toggle", (ev) => ev.target.querySelectorAll?.(".CodeMirror").forEach((el) => el.CodeMirror?.refresh()), true);
}
