// wjtest's web UI: a list of files beside an editor, as the Library's pages show what something is
// made of (a toolset's definition and scripts, an environment's file and its toolsets'). (ui/app.js
// loads the modules.)
import { state } from "./core.js";
import { esc } from "./helpers.js";
import { badge, btn, guardBtn } from "./screentools.js";
import { codeMirror } from "./blueprints.js";

export const langOf = (n) => (/\.ps1$/i.test(n) ? "powershell" : /\.toml$/i.test(n) ? "toml" : /\.json$/i.test(n) ? "javascript" : "shell");
// A definition as it is in the file it's a table of: its own tables' headings under its name
// ([macos] in c: [c.macos]), and back. text: as the daemon writes it, a value to a line.
export const tomlUnder = (text, name) => text.replace(/^\[/gm, `[${name}.`);
export const tomlOut = (text, name) => text.split("\n").map((l) => {
  const t = l.trimStart();
  return t.startsWith(`[${name}.`) ? `[${t.slice(name.length + 2)}` : t.trimEnd() === `[${name}]` ? "" : l;
}).join("\n");
// A toolset's definition, for reading: in wjtest's recipes, or this computer's config.toml.
export const tsTable = (id, own) => (own ? `toolsets.${id}` : id);
export const tsFile = (own) => (own ? "config.toml" : "toolsets.toml");
export const tsText = (d, id, own) => `[${tsTable(id, own)}]\n${tomlUnder(d.toml || "", tsTable(id, own))}`;
// Edits aren't lost to a link or a reload unasked (one editor at a time).
let leaveGuard = null;
export const leaveOk = () => { if (leaveGuard) leaveGuard.ok = true; };

// groups: [{label (html), files: [{name, text, editable, added, info, title}], empty (text when
// none)}]. Only editable files are changed; the footer (Save, Discard edits) is there when one is.
// save(files): the editable ones, {name, text, changed, added}; what it throws is said in the
// footer, the edits kept. add: {label, title, group: its index, make: async () => {name, text} |
// null}. onChange(file, text): each edit. creating: a new one (always saved, never discarded).
// A file's head: a line above its text that isn't edited (setHead changes it). A file's saved: what it is saved as, when its text is an edit made elsewhere. guard: false when
// the page guards its edits itself.
export async function filesEditor(host, { groups, save, add = null, creating = false, onChange = null, open = "", guard = true }) {
  const files = groups.flatMap((g, gi) => g.files.map((f) => Object.assign(f, { gi, orig: f.added ? null : f.saved ?? f.text })));
  let cur = Math.max(0, files.findIndex((f) => f.name === open)), CM = null, cm = null, ta = null;
  const editable = files.some((f) => f.editable) || !!add;
  const textOf = (f) => (f.doc ? f.doc.getValue() : f.text);
  const changed = (f) => f.added || textOf(f) !== f.orig;
  const dirty = () => files.some((f) => f.editable && changed(f));
  const fileBtn = (f) => {
    const k = files.indexOf(f), cut = f.name.lastIndexOf("/") + 1;
    return `<button type="button" class="bpfile${k === cur ? " on" : ""}" data-fvfile="${k}" title="${esc(f.title || f.name)}">
      <span class="bpfname mono">${cut ? `<span class="bpfdir">${esc(f.name.slice(0, cut))}</span>` : ""}${esc(f.name.slice(cut))}</span>${f.editable && f.added && !creating ? badge("new", "warn") : f.editable && !f.added && changed(f) ? badge("edited", "warn") : ""}</button>`;
  };
  const listHtml = () => groups.map((g, gi) => `<div class="bpgroup"><div class="bpinh">${g.label}</div>${files.filter((f) => f.gi === gi).map(fileBtn).join("")
    || `<div class="muted fvnone">${esc(g.empty || "None.")}</div>`}</div>`).join("")
    + (add ? `<div class="row" style="margin-top:8px">${btn(add.label, { fvadd: "1", title: add.title || "" })}</div>` : "");
  const headHtml = () => {
    const f = files[cur];
    return `<span class="mono">${esc(f.name)}</span><span class="muted">${esc(f.info || "")}</span>
      <div class="spacer"></div>${f.editable && f.added && f.removable ? btn("Leave out", { fvdrop: String(cur), title: "Not saved with it" }) : ""}`;
  };
  const footHtml = () => `<span class="bpstat fvstat" role="status">${dirty() ? `${badge("unsaved", "warn")} ${creating ? "" : guardBtn("Discard edits", { fvdiscard: "1", title: "Throws away every unsaved edit." })}` : ""}</span>
      <div class="spacer"></div>${btn("Save", { fvsave: "1" }, dirty() || creating ? "primary" : "")}`;
  host.innerHTML = `<div class="bpfiles"><div class="bplist fvlist">${listHtml()}</div>
    <div class="bped"><div class="row bpedhead">${headHtml()}</div><div class="fvhead mono" hidden></div><div id="bpeditor"></div>
      ${editable ? `<div class="row bpfoot">${footHtml()}</div>` : ""}</div></div>`;
  const redraw = (keepStat = false) => {
    host.querySelector(".fvlist").innerHTML = listHtml();
    host.querySelector(".bpedhead").innerHTML = headHtml();
    if (editable && !keepStat) host.querySelector(".bpfoot").innerHTML = footHtml();
  };
  const ed = host.querySelector("#bpeditor");
  const drawHead = () => {
    const el = host.querySelector(".fvhead");
    el.textContent = files[cur].head || "";
    el.hidden = !files[cur].head;
  };
  const load = (k) => {
    cur = k;
    drawHead();
    if (cm) { cm.swapDoc(files[k].doc); cm.setOption("readOnly", !files[k].editable); } else { ta.value = files[k].text; ta.readOnly = !files[k].editable; }
  };
  try {
    CM = await codeMirror();
    for (const f of files) f.doc = CM.Doc(f.text, langOf(f.name));
    cm = CM(ed, { value: "", lineNumbers: true, readOnly: true, indentUnit: 2, tabSize: 4, lineWrapping: false, viewportMargin: 50 });
    let was = false;
    cm.on("change", () => {
      const f = files[cur], mark = changed(f), now = dirty();
      onChange?.(f, textOf(f));
      if (now !== was || mark !== !!f.marked) { was = now; f.marked = mark; redraw(); }
    });
  } catch (_) {
    ed.innerHTML = '<textarea class="mono bpta" spellcheck="false"></textarea>';
    ta = ed.querySelector("textarea");
    ta.addEventListener("input", () => { files[cur].text = ta.value; onChange?.(files[cur], ta.value); });
  }
  load(cur);
  const show = (k) => { load(k); redraw(true); };
  if (editable && guard) {
    const unload = (ev) => { if (dirty()) { ev.preventDefault(); ev.returnValue = ""; } };
    const links = (ev) => {
      const a = ev.target.closest?.("a[href^='#/']");
      if (!a || a.closest("dialog") || a.hasAttribute("data-keepedits") || !dirty() || leaveGuard?.ok) return;
      if (!confirm("Leave without saving? The edits are lost.")) { ev.preventDefault(); ev.stopPropagation(); }
    };
    window.addEventListener("beforeunload", unload);
    document.addEventListener("click", links, true);
    leaveGuard = { ok: false };
    state.cleanup.push(() => { window.removeEventListener("beforeunload", unload); document.removeEventListener("click", links, true); leaveGuard = null; });
  }
  host.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-fvfile], [data-fvdrop], [data-fvadd], [data-fvsave], [data-fvdiscard]");
    if (!b) return;
    if (b.dataset.fvfile) { show(Number(b.dataset.fvfile)); return; }
    if (b.dataset.fvdrop) {
      files.splice(Number(b.dataset.fvdrop), 1);
      load(0);
      redraw();
      return;
    }
    if (b.dataset.fvdiscard) {
      for (const [k, f] of [...files.entries()].reverse()) {
        if (!f.editable) continue;
        if (f.added) files.splice(k, 1);
        else if (f.doc) f.doc.setValue(f.orig);
        else f.text = f.orig;
      }
      load(Math.min(cur, files.length - 1));
      redraw();
      return;
    }
    if (b.dataset.fvadd) {
      const got = await add.make();
      if (!got) return;
      const at = files.findIndex((x) => x.gi === add.group && x.name === got.name);
      if (at >= 0) { show(at); return; }
      const f = { ...got, gi: add.group, editable: true, added: true, removable: true, orig: null, doc: CM ? CM.Doc(got.text, langOf(got.name)) : null };
      const last = files.map((x) => x.gi).lastIndexOf(add.group);
      files.splice(last + 1, 0, f);
      show(files.indexOf(f));
      redraw();
      return;
    }
    // Save: checked by the daemon first.
    const stat = host.querySelector(".fvstat");
    b.disabled = true;
    stat.innerHTML = '<span class="muted">Checking…</span>';
    try {
      await save(files.filter((f) => f.editable).map((f) => ({ name: f.name, text: textOf(f), changed: changed(f), added: !!f.added, key: f.key })));
      leaveOk();
    } catch (e) {
      stat.innerHTML = `${badge("not saved", "bad")} ${esc(e.message)}`;
    } finally { b.disabled = false; }
  });
  return { dirty, files, textOf, setHead: (f, head) => { f.head = head; drawHead(); }, setText: (name, text) => { const f = files.find((x) => x.name === name); if (f) { if (f.doc) f.doc.setValue(text); else f.text = text; } } };
}
