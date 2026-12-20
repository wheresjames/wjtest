// wjtest's web UI: Inside a disk: files, diffs, exports. (ui/app.js loads the modules.)
import { $main, API, authHeaders, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { gb, holdBtn } from "./screentools.js";
import { hubSideRefresh } from "./machines.js";
import { dialog } from "./workbench.js";

// ---- inside a disk: files, diffs, exports (libguestfs, qemu-img) ----------------------------------
export const when2 = (t) => (t ? new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ") : "");
export const sizeTxt = (b) => (b >= 1024 ** 3 ? gb(b) : b >= 1024 ** 2 ? `${(b / 1024 ** 2).toFixed(1)} MiB` : b >= 1024 ? `${(b / 1024).toFixed(0)} KiB` : `${b} B`);

// A job's end: asked of the computer whose page started it (where: its node, "" this one), not
// whichever page is open when it ends.
export async function waitJob(id, pre, where = state.where || "") {
  for (;;) {
    const j = await api(`/jobs/${id}`, { where });
    if (pre) {
      try { pre.textContent = String(await api(`/jobs/${id}/log`, { where })).replace(/\x1b\[[0-9;]*m/g, "").split("\n").slice(-6).join("\n"); } catch (_) { /* later */ }
    }
    if (!["queued", "running"].includes(j.state)) return j;
    await new Promise((ok) => setTimeout(ok, 1000));
  }
}

// A disk's files, read-only, without booting it.
// The file browser: a fixed-size window like a file manager's. Folders in a tree on the left
// (loaded as they open), the folder's contents in a sortable list, a file's start in a preview
// under it. Back, forward and up; a filter; the keyboard (arrows, Enter, Backspace).
const FB_ICON = {
  d: '<svg viewBox="0 0 16 16" class="fbi dir"><path d="M1.5 3.5h4.2l1.4 1.6h7.4v8.4H1.5z"/></svg>',
  f: '<svg viewBox="0 0 16 16" class="fbi file"><path d="M3.5 1.5h6l3 3v10h-9z M9.5 1.5v3h3"/></svg>',
  l: '<svg viewBox="0 0 16 16" class="fbi link"><path d="M3.5 1.5h6l3 3v10h-9z"/><path d="M6 11l4-4 M7 7h3v3"/></svg>',
  o: '<svg viewBox="0 0 16 16" class="fbi other"><circle cx="8" cy="8" r="5.5"/></svg>',
};
const fbMode = (e) => ({ d: "d", l: "l", f: "-" }[e.kind] || "?") +
  [6, 3, 0].map((sh) => { const m = (e.mode >> sh) & 7; return (m & 4 ? "r" : "-") + (m & 2 ? "w" : "-") + (m & 1 ? "x" : "-"); }).join("");
// A folder, or a link to one (e.dir: a reader that says where its links lead, a device's).
const fbDir = (e) => e.kind === "d" || (e.kind === "l" && Boolean(e.dir));
// Files shown as what they are in the preview, by extension: images at once, video and audio
// when asked (Play), each read whole (up to FB_MEDIA_MAX) into a blob: URL.
const FB_MEDIA = {
  jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", gif: "image/gif", webp: "image/webp", bmp: "image/bmp",
  ico: "image/x-icon", avif: "image/avif", heic: "image/heic", svg: "image/svg+xml",
  mp4: "video/mp4", m4v: "video/mp4", webm: "video/webm", "3gp": "video/3gpp", mkv: "video/x-matroska", mov: "video/quicktime",
  mp3: "audio/mpeg", m4a: "audio/mp4", aac: "audio/aac", ogg: "audio/ogg", opus: "audio/ogg", wav: "audio/wav", flac: "audio/flac",
};
const FB_IMAGE_MAX = 32 * 1024 * 1024, FB_MEDIA_MAX = 64 * 1024 * 1024;
const fbMedia = (path) => FB_MEDIA[(path.match(/\.([^./]+)$/)?.[1] || "").toLowerCase()] || "";
const fbJoin = (dir, name) => (dir === "/" ? "" : dir) + "/" + name;
const fbParent = (p) => (p === "/" ? "/" : p.replace(/\/[^/]+$/, "") || "/");

export function browseDisk(guest, id, label) {
  const q = (o) => new URLSearchParams({ id, ...o }).toString();
  const at = `/disks/${encodeURIComponent(guest)}`;
  browseFiles(`Files of ${guest}: ${label}`, { ls: (path) => `${at}/ls?${q({ path })}`, cat: (path) => `${at}/cat?${q({ path })}`, zip: (path) => `${at}/zip?${q({ path })}` });
}

// Any file system the daemon reads: src.ls(path) and src.cat(path) are API paths answering as
// /disks/<m>/ls and /cat do (a disk, a container image, a running container, a device);
// src.zip(path) a folder's .zip, src.zipSome(path, names) some of its items' (offered for several
// selected); src.start the folder it opens in ("/"); src.reading what a
// folder being read says. src.write (its files changed here, a device's for its holder):
// {upload(folder, File, replace, progress(percent, onDevice), AbortSignal), mkdir(path), rename(path, name),
// move(path, folder), remove(path)}, each a
// Promise of the path it made or changed; an upload onto a name that's there says "is there
// already", and is asked again with replace once confirmed.
export function browseFiles(title, src, note = "") {
  const cols = [["name", "Name"], ["size", "Size"], ["mtime", "Modified"], ["mode", "Permissions"]];
  dialog(title, `${note ? `<p class="muted fb-note">${note}</p>` : ""}<div class="fb">
    <div class="fb-bar">
      <button type="button" class="fb-btn" data-nav="back" title="Back (Alt+←)">←</button>
      <button type="button" class="fb-btn" data-nav="fwd" title="Forward (Alt+→)">→</button>
      <button type="button" class="fb-btn" data-nav="up" title="Up a folder (Backspace)">↑</button>
      <div class="fb-path" data-crumbs></div>
      <input class="fb-filter" data-filter type="search" placeholder="Filter this folder" autocomplete="off">
      ${src.zipSome ? '<a class="fb-zip" data-zipsome href="#" title="The selected items as one .zip" hidden></a>' : ""}
      ${src.zip ? '<a class="fb-zip" data-zip href="#" title="Download this folder and everything in it as a .zip">Download folder</a>' : ""}
    </div>
    ${src.write ? `<div class="fb-acts" data-acts><label class="fb-btn fb-up" title="Files sent into this folder (or drop them on the list)">Upload…<input type="file" multiple hidden data-upload></label>
      <button type="button" class="fb-btn" data-wr="mkdir" title="A new folder in this one">New folder…</button>
      <button type="button" class="fb-btn" data-wr="rename" title="Another name for the selected item (F2)" disabled>Rename…</button>
      <button type="button" class="fb-btn" data-wr="move" title="The selected items into another folder (or drag them onto one)" disabled>Move…</button>
      ${holdBtn("Delete", { wr: "delete", title: "Removes the selected items; a folder with everything in it." })}
      <span class="muted fb-wrsay" data-wrsay></span><button type="button" class="fb-btn" data-wrstop hidden>Cancel</button></div>` : ""}
    <div class="fb-main">
      <div class="fb-tree" data-tree role="tree"></div>
      <div class="fb-right">
        <div class="fb-list" data-list tabindex="0"><table class="fb-table"><thead><tr>${cols.map(([k, t]) =>
          `<th data-sort="${k}" class="${k === "size" ? "num" : ""}">${t}<span class="fb-arrow"></span></th>`).join("")}</tr></thead>
          <tbody data-rows></tbody></table><div class="fb-msg" data-msg></div></div>
        <div class="fb-view" data-view hidden></div>
      </div>
    </div>
    <div class="fb-status" data-status></div></div>`, { submit: "", wide: true, cls: "fbdlg", closeX: true, onOpen: (dlg) => {
    const $ = (sel) => dlg.querySelector(sel);
    const cache = new Map();             // path → entries (or a Promise while it loads)
    const open = new Set(["/"]);         // folders open in the tree
    const st = { cwd: "/", back: [], fwd: [], sort: "name", asc: true, sel: null, more: new Set(), filter: "", viewing: null };
    // What's selected: the row last clicked (sel), and those added to it (Ctrl or ⌘, Shift).
    const picked = () => [...new Set([st.sel, ...st.more].filter(Boolean))];

    const load = (path) => {
      if (!cache.has(path)) {
        const p = api(src.ls(path)).then((r) => { cache.set(path, r.entries); return r.entries; })
          .catch((e) => { cache.delete(path); throw e; });
        cache.set(path, p);
      }
      return Promise.resolve(cache.get(path));
    };
    const loaded = (path) => (Array.isArray(cache.get(path)) ? cache.get(path) : null);

    // ---- the tree
    const tree = () => {
      const rows = [];
      const walk = (path, name, depth, link = "") => {
        const kids = loaded(path);
        const isOpen = open.has(path);
        const leaf = kids && !kids.some(fbDir);
        rows.push(`<div class="fb-node${path === st.cwd ? " cur" : ""}" role="treeitem" data-tpath="${esc(path)}" style="--d:${depth}">
          <span class="fb-tw" data-toggle="${esc(path)}">${leaf ? "" : isOpen ? "▾" : "▸"}</span>${FB_ICON.d}<span class="fb-tn">${esc(name)}</span>${link ? `<span class="muted" title="${esc(link)}"> →</span>` : ""}</div>`);
        if (isOpen && kids) kids.filter(fbDir).forEach((e) => walk(fbJoin(path, e.name), e.name, depth + 1, e.kind === "l" ? e.link : ""));
      };
      walk("/", "/", 0);
      $("[data-tree]").innerHTML = rows.join("");
      $("[data-tree] .cur")?.scrollIntoView({ block: "nearest" });
    };

    // ---- the list
    const shown = () => {
      const all = loaded(st.cwd) || [];
      const f = st.filter.toLowerCase();
      const hit = f ? all.filter((e) => e.name.toLowerCase().includes(f)) : all.slice();
      const k = st.sort, dir = st.asc ? 1 : -1;
      // Folders show no size, so they don't sort by one; ties stay A-Z either way.
      const val = (e) => (k === "size" && fbDir(e) ? 0 : e[k] || 0);
      // Ties (folders' sizes, say) stay A-Z whichever way the column sorts.
      const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" });
      hit.sort((a, b) => (fbDir(a) !== fbDir(b) ? (fbDir(a) ? -1 : 1)
        : k === "name" ? byName(a, b) * dir : (val(a) - val(b)) * dir || byName(a, b)));
      return hit;
    };
    const list = () => {
      const entries = shown();
      $("[data-rows]").innerHTML = entries.map((e) => {
        const p = fbJoin(st.cwd, e.name);
        return `<tr class="${p === st.sel || st.more.has(p) ? "sel" : ""}" data-path="${esc(p)}" data-kind="${fbDir(e) ? "d" : e.kind}"${src.write ? ' draggable="true"' : ""}>
          <td class="fb-name">${fbDir(e) ? FB_ICON.d : FB_ICON[e.kind] || FB_ICON.o}<span>${esc(e.name)}</span>${e.kind === "l" ? `<span class="muted"> → ${esc(e.link)}</span>` : ""}</td>
          <td class="num">${fbDir(e) ? "" : sizeTxt(e.size)}</td><td>${when2(e.mtime)}</td><td class="mono">${fbMode(e)}</td></tr>`;
      }).join("");
      dlg.querySelectorAll("[data-sort]").forEach((th) => {
        th.classList.toggle("on", th.dataset.sort === st.sort);
        th.querySelector(".fb-arrow").textContent = th.dataset.sort === st.sort ? (st.asc ? " ▲" : " ▼") : "";
      });
      const all = loaded(st.cwd) || [];
      $("[data-msg]").textContent = !all.length ? "This folder is empty." : !entries.length ? "Nothing matches the filter." : "";
      const files = all.filter((e) => !fbDir(e));
      $("[data-status]").textContent = `${entries.length === all.length ? "" : `${entries.length} of `}${all.length} item${all.length === 1 ? "" : "s"}`
        + ` · ${all.length - files.length} folder${all.length - files.length === 1 ? "" : "s"}, ${files.length} file${files.length === 1 ? "" : "s"}`
        + ` (${sizeTxt(files.reduce((t, e) => t + (e.kind === "f" ? e.size : 0), 0))})`;
      acts();
    };
    const crumbs = () => {
      const parts = st.cwd.split("/").filter(Boolean);
      $("[data-crumbs]").innerHTML = `<button type="button" data-dir="/">/</button>` +
        parts.map((p, k) => `<button type="button" data-dir="/${esc(parts.slice(0, k + 1).join("/"))}">${esc(p)}</button>`).join('<span class="fb-sep">›</span>');
      $("[data-crumbs]").scrollLeft = 1e6;
      $('[data-nav="back"]').disabled = !st.back.length;
      $('[data-nav="fwd"]').disabled = !st.fwd.length;
      $('[data-nav="up"]').disabled = st.cwd === "/";
      // Download folder: the folder shown, as a .zip streamed by the daemon.
      const z = $("[data-zip]");
      if (z) z.href = `${API}${state.base}${src.zip(st.cwd)}`;
    };

    // ---- going places
    const go = async (path, how = "push") => {
      if (path === st.cwd && loaded(path)) return;
      if (how === "push" && path !== st.cwd) { st.back.push(st.cwd); st.fwd = []; }
      const from = st.cwd;
      st.cwd = path; st.filter = ""; $("[data-filter]").value = "";
      st.sel = null; st.more.clear();
      closeView();
      crumbs();
      $("[data-rows]").innerHTML = "";
      $("[data-msg]").textContent = cache.has(path) ? "" : (src.reading ?? "Reading the folder… (opening the disk takes a few seconds the first time)");
      try {
        await load(path);
        // The tree shows where this is: each folder above it open (and read).
        const parts = path.split("/").filter(Boolean);
        for (let k = 0; k <= parts.length; k++) {
          const a = "/" + parts.slice(0, k).join("/");
          open.add(a);
          await load(a).catch(() => {});
        }
        if (st.cwd !== path) return;           // went elsewhere meanwhile
        // Up a level: the folder just left stays selected, as in a file manager.
        if (fbParent(from) === path && from !== path) st.sel = from;
        tree(); list();
        $("[data-list] tr.sel")?.scrollIntoView({ block: "nearest" });
      } catch (e) {
        if (st.cwd !== path) return;
        $("[data-msg]").innerHTML = `<span class="badge bad">error</span> ${esc(e.message)}`;
        tree();
      }
    };
    let blobUrl = "";
    const dropBlob = () => { if (blobUrl) URL.revokeObjectURL(blobUrl); blobUrl = ""; };
    const closeView = () => { dropBlob(); st.viewing = null; $("[data-view]").hidden = true; $("[data-view]").innerHTML = ""; };
    // The whole file (it fits: total <= max) as a blob: URL of its type, for <img>, <video>, <audio>.
    const whole = async (url, buf, total, type) => {
      let data = buf;
      if (total > buf.length) {
        const r = await fetch(`${url}&limit=${total}`, { credentials: "same-origin", headers: authHeaders() });
        if (!r.ok) throw new Error(await r.text());
        data = new Uint8Array(await r.arrayBuffer());
      }
      dropBlob();
      blobUrl = URL.createObjectURL(new Blob([data], { type }));
      return blobUrl;
    };
    const view = async (path) => {
      st.viewing = path;
      const v = $("[data-view]");
      v.hidden = false;
      const head = (extra) => `<div class="fb-vhead">${FB_ICON.f}<strong>${esc(path.split("/").pop())}</strong>${extra}
        <span class="spacer"></span><button type="button" class="fb-btn" data-close title="Close the preview (Esc)">✕</button></div>`;
      v.innerHTML = head('<span class="muted">reading…</span>') + '<div class="fb-vbody"></div>';
      const url = `${API}${state.base}${src.cat(path)}`;
      const r = await fetch(`${url}&limit=262144`, { credentials: "same-origin", headers: authHeaders() });
      if (st.viewing !== path) return;
      if (!r.ok) {
        const msg = await r.text();
        if (/directory/i.test(msg)) { go(path); return; }   // a link to a folder
        v.innerHTML = head("") + `<div class="fb-vbody"><p><span class="badge bad">error</span> ${esc(msg)}</p></div>`;
        return;
      }
      const buf = new Uint8Array(await r.arrayBuffer());
      const total = Number(r.headers.get("X-File-Size") || buf.length);
      const binary = buf.slice(0, 8192).includes(0);
      const big = total > 64 * 1024 * 1024;
      const type = fbMedia(path), kind = type.split("/")[0];
      const fits = total <= (kind === "image" ? FB_IMAGE_MAX : FB_MEDIA_MAX);
      v.innerHTML = head(`<span class="muted">${sizeTxt(total)}</span><a href="${url}&download=1&limit=${64 * 1024 * 1024}">Download${big ? " (the first 64 MiB)" : ""}</a>`)
        + `<div class="fb-vbody">${type && fits ? (kind === "image" ? '<p class="muted">reading…</p>'
            : `<p><button type="button" class="btn" data-play>▶ Play</button> <span class="muted">reads all ${sizeTxt(total)}</span></p>`)
          : type ? `<p class="muted">Too big for a preview (over ${sizeTxt(kind === "image" ? FB_IMAGE_MAX : FB_MEDIA_MAX)}).</p>`
          : binary ? '<p class="muted">A binary file: no preview.</p>'
          : `<pre>${esc(new TextDecoder().decode(buf))}${total > buf.length ? "\n… (the first 256 KiB)" : ""}</pre>`}</div>`;
      if (!type || !fits) return;
      const body = v.querySelector(".fb-vbody");
      const show = async () => {
        try {
          const src = await whole(url, buf, total, type);
          if (st.viewing !== path) return;
          body.innerHTML = kind === "image" ? `<div class="fb-media"><img alt="${esc(path.split("/").pop())}" src="${src}"></div>`
            : `<div class="fb-media"><${kind} controls autoplay src="${src}"></${kind}></div>`;
          body.querySelector("img")?.addEventListener("error", () => { body.innerHTML = '<p class="muted">This browser can\'t show this image.</p>'; });
          body.querySelector("video, audio")?.addEventListener("error", () => { body.innerHTML = `<p class="muted">This browser can't play this ${kind}.</p>`; });
        } catch (e) { if (st.viewing === path) body.innerHTML = `<p><span class="badge bad">error</span> ${esc(e.message)}</p>`; }
      };
      if (kind === "image") show();
      else body.querySelector("[data-play]").addEventListener("click", (ev) => { ev.target.disabled = true; ev.target.textContent = "reading…"; show(); });
    };
    const activate = (tr) => {
      if (!tr) return;
      const p = tr.dataset.path;
      if (tr.dataset.kind === "d") go(p); else view(p);
    };
    const selName = () => (st.sel ? st.sel.split("/").pop() : "");
    const acts = () => {
      const some = $("[data-zipsome]");
      if (some) {
        const p = picked();
        some.hidden = p.length < 2;
        some.textContent = `Download ${p.length}`;
        some.href = p.length < 2 ? "#" : `${API}${state.base}${src.zipSome(st.cwd, p.map((x) => x.split("/").pop()))}`;
      }
      if (!src.write) return;
      const n = picked().length;
      dlg.querySelectorAll('[data-wr="move"], [data-wr="delete"]').forEach((b) => { b.disabled = !n; });
      $('[data-wr="rename"]').disabled = n !== 1;
      $('[data-wr="delete"]').textContent = n > 1 ? `Delete ${n}` : "Delete";
    };
    // Changes one after another (an upload's, a move's, a delete's), until one fails or Cancel.
    let stop = null;
    const batch = async (items, doing, fn) => {
      const ctl = (stop = new AbortController());
      const btn = $("[data-wrstop]");
      btn.hidden = false;
      let last = null;
      try {
        for (const [k, it] of items.entries()) {
          if (ctl.signal.aborted) break;
          last = (await fn(it, (what) => say(`${what}${items.length > 1 ? ` (${k + 1} of ${items.length})` : ""}`), ctl.signal)) ?? last;
        }
      } catch (e) {
        if (!ctl.signal.aborted) toast(`${doing}: ${e.message}`, true);
      } finally {
        btn.hidden = true;
        stop = null;
        say("");
      }
      return last;
    };
    const moveInto = async (paths, into) => {
      const from = st.cwd;
      paths = paths.filter((p) => fbParent(p) !== into && p !== into && !into.startsWith(`${p}/`));
      if (!paths.length) return;
      await batch(paths, "move", (p, tell) => { tell(`moving ${p.split("/").pop()}…`); return src.write.move(p, into); });
      cache.delete(into);
      cache.delete(from);             // read again when it's next shown, if not now
      if (paths.includes(st.viewing)) closeView();
      if (st.cwd === from) await changed(null);
    };
    // A change made: the folder read again, the tree too; `pick` selected after.
    const changed = async (pick = null) => {
      cache.delete(st.cwd);
      [...cache.keys()].filter((k) => k.startsWith(st.cwd === "/" ? "/" : `${st.cwd}/`)).forEach((k) => cache.delete(k));
      try { await load(st.cwd); } catch (e) { $("[data-msg]").innerHTML = `<span class="badge bad">error</span> ${esc(e.message)}`; }
      st.sel = pick; st.more.clear();
      tree(); list(); acts();
      $("[data-list] tr.sel")?.scrollIntoView({ block: "nearest" });
    };
    const say = (t) => { const el = $("[data-wrsay]"); if (el) el.textContent = t; };
    const ask = (title, label, value, submit) => dialog(title, `<label class="fld"><span>${esc(label)}</span>
      <input class="text" name="v" value="${esc(value)}" autocomplete="off" spellcheck="false" required></label>`, { submit })
      .then((r) => (r ? String(r.v || "").trim() : ""));
    const upload = async (files) => {
      if (!src.write || !files?.length) return;
      const into = st.cwd;
      const last = await batch([...files], "upload", async (f, tell, signal) => {
        const sending = (pct, onDevice) => tell(onDevice ? `putting ${f.name} on the device: ${pct}%`
          : pct < 100 ? `sending ${f.name}: ${pct}%` : `putting ${f.name} on the device…`);
        sending(0);
        try {
          return await src.write.upload(into, f, false, sending, signal);
        } catch (e) {
          if (!/is there already/.test(e.message)) throw e;
          const ok = await dialog(`Replace ${f.name}?`, `<p>${esc(f.name)} is in ${esc(into)} already: it's replaced by the one sent.</p>`, { submit: "Replace" });
          return ok ? src.write.upload(into, f, true, sending, signal) : null;
        }
      });
      cache.delete(into);
      if (st.cwd === into) await changed(last);
    };
    // how: "" one row; "add" (Ctrl or ⌘) one more, or one less; "range" (Shift) from the last one.
    const select = (tr, preview = true, how = "") => {
      if (!tr) return;
      const p = tr.dataset.path;
      if (how === "add" && src.write) {
        if (st.sel) st.more.add(st.sel);
        if (st.more.has(p)) { st.more.delete(p); st.sel = [...st.more].pop() || null; st.more.delete(st.sel); }
        else st.sel = p;
        preview = false;
      } else if (how === "range" && src.write && st.sel) {
        const rows = [...dlg.querySelectorAll("[data-rows] tr")].map((r) => r.dataset.path);
        const [a, b] = [rows.indexOf(st.sel), rows.indexOf(p)].sort((x, y) => x - y);
        rows.slice(a, b + 1).forEach((x) => st.more.add(x));
        st.sel = p;
        preview = false;
      } else {
        st.more.clear();
        st.sel = p;
      }
      acts();
      dlg.querySelectorAll("[data-rows] tr").forEach((x) => x.classList.toggle("sel", x.dataset.path === st.sel || st.more.has(x.dataset.path)));
      tr.scrollIntoView({ block: "nearest" });
      if (preview && tr.dataset.kind !== "d") view(st.sel);
    };

    // ---- events
    dlg.addEventListener("click", (ev) => {
      const t = ev.target;
      const nav = t.closest("[data-nav]");
      if (nav) {
        if (nav.dataset.nav === "up") go(fbParent(st.cwd));
        else if (nav.dataset.nav === "back" && st.back.length) { st.fwd.push(st.cwd); go(st.back.pop(), "none"); }
        else if (nav.dataset.nav === "fwd" && st.fwd.length) { st.back.push(st.cwd); go(st.fwd.pop(), "none"); }
        return;
      }
      if (t.closest("[data-close]")) { closeView(); return; }
      const crumb = t.closest("[data-crumbs] [data-dir]");
      if (crumb) { go(crumb.dataset.dir); return; }
      const tog = t.closest("[data-toggle]");
      if (tog) {
        const p = tog.dataset.toggle;
        if (open.has(p) && p !== "/") { open.delete(p); tree(); } else { open.add(p); load(p).then(tree, () => {}); tree(); }
        return;
      }
      const node = t.closest("[data-tpath]");
      if (node) { go(node.dataset.tpath); return; }
      const th = t.closest("[data-sort]");
      if (th) {
        if (st.sort === th.dataset.sort) st.asc = !st.asc; else { st.sort = th.dataset.sort; st.asc = th.dataset.sort === "name"; }
        list(); return;
      }
      const wr = t.closest("[data-wr]");
      if (wr && src.write && !wr.disabled) {
        (async () => {
          try {
            if (wr.dataset.wr === "mkdir") {
              const name = await ask("New folder", `In ${st.cwd}`, "", "Make");
              if (name) await changed(await src.write.mkdir(fbJoin(st.cwd, name)));
            } else if (wr.dataset.wr === "rename" && st.sel) {
              const name = await ask(`Rename ${selName()}`, "New name", selName(), "Rename");
              if (name && name !== selName()) { const was = st.sel; await changed(await src.write.rename(was, name)); if (st.viewing === was) closeView(); }
            } else if (wr.dataset.wr === "move" && st.sel) {
              const paths = picked();
              const into = await ask(`Move ${paths.length > 1 ? `${paths.length} items` : selName()}`, "Into the folder", st.cwd, "Move");
              if (into) await moveInto(paths, into.startsWith("/") ? into.replace(/\/+$/, "") || "/" : fbJoin(st.cwd, into));
            } else if (wr.dataset.wr === "delete" && st.sel) {
              const paths = picked(), from = st.cwd;
              await batch(paths, "delete", (p, tell) => { tell(`deleting ${p.split("/").pop()}…`); return src.write.remove(p); });
              if (paths.includes(st.viewing)) closeView();
              cache.delete(from);
              if (st.cwd === from) await changed(null);
            }
          } catch (e) { say(""); toast(e.message, true); }
        })();
        return;
      }
      const tr = t.closest("[data-rows] tr");
      if (tr) select(tr, true, ev.ctrlKey || ev.metaKey ? "add" : ev.shiftKey ? "range" : "");
    });
    if (src.write) {
      $("[data-upload]").addEventListener("change", (ev) => { const fs = [...ev.target.files]; ev.target.value = ""; upload(fs); });
      $("[data-wrstop]").addEventListener("click", () => stop?.abort());
      const lst = $("[data-list]");
      const MOVING = "application/x-wjtest-paths";
      // A folder a move can go into: a folder's row in the list, or one in the tree.
      const target = (ev) => {
        const t = ev.target.closest?.('[data-rows] tr[data-kind="d"], [data-tpath]');
        return t ? (t.dataset.path || t.dataset.tpath) : null;
      };
      const mark = (el) => {
        dlg.querySelectorAll(".fb-into").forEach((x) => { if (x !== el) x.classList.remove("fb-into"); });
        el?.classList.add("fb-into");
      };
      dlg.addEventListener("dragstart", (ev) => {
        const tr = ev.target.closest?.("[data-rows] tr");
        if (!tr) return;
        if (!picked().includes(tr.dataset.path)) select(tr, false);
        ev.dataTransfer.setData(MOVING, JSON.stringify(picked()));
        ev.dataTransfer.effectAllowed = "move";
      });
      dlg.addEventListener("dragover", (ev) => {
        const types = ev.dataTransfer?.types || [];
        if (types.includes(MOVING)) {
          const into = target(ev);
          if (into) { ev.preventDefault(); ev.dataTransfer.dropEffect = "move"; }
          mark(into ? ev.target.closest('[data-rows] tr, [data-tpath]') : null);
        } else if (types.includes("Files") && lst.contains(ev.target)) { ev.preventDefault(); lst.classList.add("fb-drop"); }
      });
      dlg.addEventListener("dragleave", (ev) => { if (!lst.contains(ev.relatedTarget)) lst.classList.remove("fb-drop"); });
      dlg.addEventListener("dragend", () => mark(null));
      dlg.addEventListener("drop", (ev) => {
        lst.classList.remove("fb-drop");
        mark(null);
        const moving = ev.dataTransfer.getData(MOVING);
        if (moving) {
          const into = target(ev);
          if (into) { ev.preventDefault(); moveInto(JSON.parse(moving), into); }
        } else if (lst.contains(ev.target) && ev.dataTransfer.files?.length) { ev.preventDefault(); upload(ev.dataTransfer.files); }
      });
    }
    dlg.addEventListener("dblclick", (ev) => {
      const tr = ev.target.closest("[data-rows] tr");
      if (tr) activate(tr);
      const node = ev.target.closest("[data-tpath]");
      if (node && node.dataset.tpath !== "/") { open.add(node.dataset.tpath); tree(); }
    });
    $("[data-filter]").addEventListener("input", (ev) => { st.filter = ev.target.value; list(); });
    dlg.addEventListener("keydown", (ev) => {
      const inFilter = ev.target.matches("[data-filter]");
      if (ev.altKey && ev.key === "ArrowLeft") { ev.preventDefault(); $('[data-nav="back"]').click(); return; }
      if (ev.altKey && ev.key === "ArrowRight") { ev.preventDefault(); $('[data-nav="fwd"]').click(); return; }
      if (ev.key === "Escape" && st.viewing) { ev.preventDefault(); closeView(); return; }   // not the dialog
      if (ev.key === "F2" && src.write && picked().length === 1 && !inFilter) { ev.preventDefault(); $('[data-wr="rename"]').click(); return; }
      if (ev.key === "a" && (ev.ctrlKey || ev.metaKey) && src.write && !inFilter && !ev.target.matches("input, textarea")) {
        ev.preventDefault();
        const rows = [...dlg.querySelectorAll("[data-rows] tr")];
        rows.forEach((r) => st.more.add(r.dataset.path));
        st.sel = st.sel || rows[0]?.dataset.path || null;
        list();
        return;
      }
      if (inFilter && ev.key !== "ArrowDown" && ev.key !== "Enter") return;
      const rows = [...dlg.querySelectorAll("[data-rows] tr")];
      const i = rows.findIndex((r) => r.dataset.path === st.sel);
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (inFilter) $("[data-list]").focus();
        select(rows[Math.max(0, Math.min(rows.length - 1, i + (ev.key === "ArrowDown" ? 1 : -1)))], true);
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        activate(rows[i] || (inFilter ? rows[0] : null));
      } else if (ev.key === "Backspace" && !inFilter) {
        ev.preventDefault();
        go(fbParent(st.cwd));
      }
    });
    crumbs();
    go(src.start || "/", "none");
    $("[data-list]").focus();
  } });
}

// A diff (disk against disk, a project image against its desktop image: diskinfo.summarize()'s
// shape) in a fixed-size window: the figures, then tabs for where the bytes went, the
// packages and the files, each scrolling on its own. diffFrame() makes the window and its
// waiting state; renderDiff() fills it.
const DF_OP = { added: ["+", "add"], changed: ["~", "chg"], removed: ["−", "del"] };
const dfOp = (op) => `<span class="df-op ${DF_OP[op][1]}" title="${op}">${DF_OP[op][0]}</span>`;
export const n0 = (n) => Number(n).toLocaleString();

export function diffFrame(title, waiting, onOpen) {
  return dialog(title, `<div class="df" data-diff><div class="df-wait"><div class="df-spin"></div><p>${waiting}</p><pre class="log" data-log hidden></pre></div></div>`,
    { submit: "", wide: true, cls: "dfdlg", onOpen });
}

export function renderDiff(box, r, note = "") {
  const pk = r.packages;
  const pkgs = [...pk.added.map(([n, v]) => ({ op: "added", n, v })), ...pk.changed.map(([n, a, b]) => ({ op: "changed", n, v: b, was: a })),
    ...pk.removed.map(([n, v]) => ({ op: "removed", n, v }))].sort((a, b) => a.n.localeCompare(b.n));
  const nFiles = r.files.filter((f) => f.type !== "d").length;
  const card = (cls, num, label, sub = "") => `<div class="df-card ${cls}${num ? "" : " zero"}"><b>${n0(num)}</b><span>${label}</span>${sub ? `<small>${sub}</small>` : ""}</div>`;
  const os = r.os && r.os.product_name ? esc(r.os.product_name) : "";
  box.innerHTML = `${note ? `<p class="df-note">${note}</p>` : ""}
    <div class="df-cards">
      <div class="df-group"><span class="df-glabel">Files</span>${card("add", r.counts.added, "added", sizeTxt(r.added_bytes))}${card("chg", r.counts.changed, "changed")}${card("del", r.counts.removed, "removed")}</div>
      <div class="df-group"><span class="df-glabel">Packages</span>${card("add", pk.added.length, "added")}${card("chg", pk.changed.length, "changed")}${card("del", pk.removed.length, "removed")}</div>
      <div class="df-meta">${os}${os ? "<br>" : ""}compared in ${r.seconds} s</div>
    </div>
    <div class="df-tabs" role="tablist">
      <button type="button" data-dtab="where" class="on">Where the bytes are</button>
      <button type="button" data-dtab="pkgs">Packages <span class="df-n">${n0(pkgs.length)}</span></button>
      <button type="button" data-dtab="files">Files <span class="df-n">${n0(nFiles)}</span></button>
    </div>
    <div class="df-panel" data-dpanel="where"></div>
    <div class="df-panel" data-dpanel="pkgs" hidden>
      <div class="df-tools"><div class="df-seg" data-pop>${["", "added", "changed", "removed"].map((o) => `<button type="button" data-v="${o}" class="${o ? "" : "on"}">${o || "all"}</button>`).join("")}</div>
        <input type="search" class="df-q" data-pq placeholder="Filter packages" autocomplete="off"><span class="df-count" data-pn></span></div>
      <div class="df-scroll"><table class="df-table"><thead><tr><th class="df-c-op"></th><th>Package</th><th>Version</th></tr></thead><tbody data-prows></tbody></table><div class="df-empty" data-pempty></div></div>
    </div>
    <div class="df-panel" data-dpanel="files" hidden>
      <div class="df-tools"><div class="df-seg" data-fop>${["", "added", "changed", "removed"].map((o) => `<button type="button" data-v="${o}" class="${o ? "" : "on"}">${o || "all"}</button>`).join("")}</div>
        <input type="search" class="df-q" data-fq placeholder="Filter by path" autocomplete="off">
        <label class="df-chk"><input type="checkbox" data-dirs> folders</label><span class="df-count" data-fn></span></div>
      <div class="df-scroll"><table class="df-table"><thead><tr><th class="df-c-op"></th><th>Path</th><th class="num df-c-size">Size</th></tr></thead><tbody data-frows></tbody></table><div class="df-empty" data-fempty></div></div>
    </div>`;
  const $ = (sel) => box.querySelector(sel);

  // Where: the added bytes by the first two levels of their path.
  const maxW = Math.max(1, ...r.where.map(([, x]) => x));
  $('[data-dpanel="where"]').innerHTML = r.where.length ? `<div class="df-scroll"><table class="df-table df-where"><thead><tr><th>Path</th><th class="num">Added</th><th class="num">Share</th><th></th></tr></thead><tbody>${r.where.map(([path, x]) =>
    `<tr><td class="mono">${esc(path)}</td><td class="num">${sizeTxt(x)}</td><td class="num muted">${r.added_bytes ? `${((100 * x) / r.added_bytes).toFixed(1)}%` : ""}</td>
      <td><div class="szbar"><span style="width:${Math.max(1, Math.round((100 * x) / maxW))}%"></span></div></td></tr>`).join("")}</tbody></table></div>`
    : '<div class="df-empty">No files were added.</div>';

  const seg = (sel, then) => $(sel).addEventListener("click", (ev) => {
    const b = ev.target.closest("button"); if (!b) return;
    $(sel).querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); then();
  });
  const segVal = (sel) => $(`${sel} button.on`).dataset.v;
  const showPkgs = () => {
    const op = segVal("[data-pop]"), q = $("[data-pq]").value.toLowerCase();
    const hit = pkgs.filter((x) => (!op || x.op === op) && (!q || x.n.toLowerCase().includes(q)));
    $("[data-prows]").innerHTML = hit.map((x) => `<tr><td>${dfOp(x.op)}</td><td>${esc(x.n)}</td>
      <td class="mono">${x.was ? `<span class="muted">${esc(x.was)} →</span> ` : ""}${esc(x.v)}</td></tr>`).join("");
    $("[data-pn]").textContent = `${n0(hit.length)} of ${n0(pkgs.length)}`;
    $("[data-pempty]").textContent = hit.length ? "" : pkgs.length ? "Nothing matches." : "No package changed.";
  };
  const LIMIT = 2000;
  const showFiles = () => {
    const op = segVal("[data-fop]"), q = $("[data-fq]").value.toLowerCase(), dirs = $("[data-dirs]").checked;
    const hit = r.files.filter((f) => (!op || f.op === op) && (dirs || f.type !== "d") && (!q || f.path.toLowerCase().includes(q)));
    $("[data-frows]").innerHTML = hit.slice(0, LIMIT).map((f) => `<tr><td>${dfOp(f.op)}</td>
      <td class="mono df-path" title="${esc(f.path)}">${esc(f.path)}${f.type === "d" ? "/" : ""}${f.link ? ` <span class="muted">→ ${esc(f.link)}</span>` : ""}</td>
      <td class="num">${f.type === "d" ? "" : f.op === "changed" && f.old_size !== undefined && f.old_size !== f.size
        ? `<span class="muted">${sizeTxt(f.old_size)} →</span> ${sizeTxt(f.size)}` : sizeTxt(f.size)}</td></tr>`).join("");
    $("[data-fn]").textContent = hit.length > LIMIT ? `the first ${n0(LIMIT)} of ${n0(hit.length)}` : `${n0(hit.length)}`;
    $("[data-fempty]").textContent = hit.length ? "" : "Nothing matches.";
  };
  seg("[data-pop]", showPkgs);
  seg("[data-fop]", showFiles);
  $("[data-pq]").addEventListener("input", showPkgs);
  $("[data-fq]").addEventListener("input", showFiles);
  $("[data-dirs]").addEventListener("input", showFiles);
  box.querySelector(".df-tabs").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-dtab]"); if (!b) return;
    box.querySelectorAll("[data-dtab]").forEach((x) => x.classList.toggle("on", x === b));
    box.querySelectorAll("[data-dpanel]").forEach((x) => { x.hidden = x.dataset.dpanel !== b.dataset.dtab; });
  });
  showPkgs();
  showFiles();
  // The packages first when no file was added (a changed package's files only change).
  if (!r.where.length && pkgs.length) box.querySelector('[data-dtab="pkgs"]').click();
}

// What one disk changed against another: files and packages (virt-diff, virt-inspector).
export async function diffDisks(guest, id, otherId, label, otherLabel) {
  let job;
  try {
    job = await api(`/disks/${encodeURIComponent(guest)}/diff`, { method: "POST", body: { id, ...(otherId ? { other_id: otherId } : {}) } });
  } catch (e) { toast(e.message, true); return; }
  diffFrame(`${otherLabel} → ${label}`, "libguestfs is reading both disks (a minute at most)…", async (dlg) => {
    const box = dlg.querySelector("[data-diff]");
    const log = dlg.querySelector("[data-log]");
    log.hidden = false;
    const j = await waitJob(job.id, log);
    if (j.state !== "done") {
      box.querySelector(".df-wait").innerHTML = `<p><span class="badge bad">${esc(j.state)}</span> the diff failed; its log is below</p>`;
      box.querySelector(".df-wait").append(log);
      return;
    }
    renderDiff(box, await api(`/diffs/${job.diff}`));
  });
}

// The disk and everything below it as one standalone qcow2.
export async function exportDisk(guest, n, label, chainBytes) {
  const f = await dialog(`Export ${guest}: ${label}`, `
    <p class="muted">One qcow2 file with this disk and everything it stands on: it needs no other file, so it
      can be handed to someone or attached to a bug report. It starts with the UEFI variables of its own.
      Up to ${sizeTxt(chainBytes)} (less: unused space is left out).</p>
    <label class="opt"><input type="checkbox" name="compress"><span>Compress <small class="muted">(smaller, a few times slower)</small></span></label>`,
  { submit: "Export" });
  if (!f) return;
  let job;
  try { job = await api(`/disks/${encodeURIComponent(guest)}/export`, { method: "POST", body: { id: n.id, compress: !!f.compress } }); }
  catch (e) { toast(e.message, true); return; }
  dialog(`Exporting ${guest}: ${label}`, '<pre class="log" data-log></pre><div data-done></div>', { submit: "", onOpen: async (dlg) => {
    const j = await waitJob(job.id, dlg.querySelector("[data-log]"));
    dlg.querySelector("[data-done]").innerHTML = j.state === "done"
      ? `<p><a href="${API}${state.base}/exports/${encodeURIComponent(job.file)}">Download ${esc(job.file)}</a>
          <span class="muted">· also in <a href="${link("settings/storage")}">Settings › Storage</a> until deleted there</span></p>`
      : `<p><span class="badge bad">${esc(j.state)}</span> the export failed (see above)</p>`;
  } });
}

// The top bar's pages that don't fit (a narrow window, a long computer name in the picker) go
// into More at its end, last ones first, so none is ever out of reach. While the page shown is
// one of them, More carries its name and is marked.
// A tab's name, without the count beside it.
const navName = (a) => (a.querySelector(".navlabel") || a).textContent.trim();
const navIco = (a) => a.querySelector(".navico")?.outerHTML || "";
// A header tab's tooltip: what the page is (its title in index.html, kept in data-tip), what
// runs there (`now`, kept in data-now; undefined: as it was), and its name first when only its
// icon shows.
export function navTip(a, now, sep = " · ") {
  a.dataset.tip ??= a.title || "";
  if (now !== undefined) { a.dataset.now = now; a.dataset.nowsep = sep; }
  const tip = [a.dataset.tip, a.dataset.now].filter(Boolean).join(a.dataset.nowsep || " · ");
  a.title = a.classList.contains("iconly") ? `${navName(a)}${tip ? `\n${tip}` : ""}` : tip;
}

// The counts on the VMs, Docker and Hardware tabs: what runs on each page now (VMs running,
// wjtest's containers, tests on real computers), shown only while something does. Asked of the
// computer shown when the page opens and again as its events come (at most every 2 s).
const COUNT_WHAT = { vms: ["VM", "VMs"], containers: ["container", "containers"], hardware: ["test on a real computer", "tests on real computers"] };
let countsTimer = null, countsLast = 0;
export function setRunCounts(c) {
  for (const el of document.querySelectorAll("#mainnav [data-count]")) {
    if (el.dataset.count === "lab") continue;          // the lab's (labNote)
    // What runs on the Machines page (VMs, wjtest's containers, tests on real computers), plus
    // the image builds under way there (each runs a VM or container of its own).
    const kinds = el.dataset.count === "machines" ? Object.keys(COUNT_WHAT) : [el.dataset.count];
    const running = kinds.reduce((s, k) => s + (Number(c?.[k]) || 0), 0);
    const building = kinds.reduce((s, k) => s + (Number(c?.[`${k}_building`]) || 0), 0);
    const n = running + building;
    const what = [...kinds.map((k) => { const x = Number(c?.[k]) || 0; return x ? `${x} ${x === 1 ? COUNT_WHAT[k][0] : COUNT_WHAT[k][1]} running` : ""; }),
      building ? `${building} image build${building === 1 ? "" : "s"} under way` : ""].filter(Boolean).join(", ");
    el.textContent = n > 99 ? "99+" : String(n);
    el.hidden = !n;
    el.classList.toggle("building", !!building && !running);
    const tab = el.parentElement;
    tab.dataset.running = String(n);
    navTip(tab, what);
    el.title = what || "nothing running";
  }
  fitNav();
}
export function refreshCounts() {
  const wait = Math.max(0, countsLast + 2000 - Date.now());
  if (countsTimer) return;
  countsTimer = setTimeout(async () => {
    countsTimer = null;
    countsLast = Date.now();
    const where = state.where;
    // A node that doesn't answer: no counts.
    const c = await api("/counts").catch(() => null);
    if (state.where === where) setRunCounts(c);
    hubSideRefresh();
  }, wait);
}

export function fitNav() {
  const nav = document.getElementById("mainnav");
  const more = document.getElementById("navmore");
  if (!nav || !more) return;
  const links = [...nav.querySelectorAll(":scope > a[data-p]:not(#startbtn)")].filter((a) => a.style.display !== "none");
  // The order they give way in: data-spill's (the Lab first); the first page (Machines) never.
  const yielding = links.filter((a) => a.dataset.spill).sort((a, b) => a.dataset.spill - b.dataset.spill);
  const btn = more.querySelector(".navmorebtn");
  const label = () => {          // More, or the page shown when it's in there
    const on = links.find((a) => a.classList.contains("spill") && a.classList.contains("on"));
    // Labels dropped (icons only): the page's icon, or a "⋯".
    const ml = more.querySelector(".navmorelabel");
    if (iconly) ml.innerHTML = on ? navIco(on) : "⋯";
    else ml.textContent = on ? navName(on) : "More";
    more.classList.toggle("iconly", iconly);
    // What runs on the pages in More, together.
    const n = links.filter((a) => a.classList.contains("spill")).reduce((t, a) => t + (Number(a.dataset.running) || 0), 0);
    const mc = document.getElementById("morecount");
    mc.textContent = n > 99 ? "99+" : String(n);
    mc.hidden = !n;
    mc.title = `${n} running on the pages in More`;
    btn.classList.toggle("on", !!on);
  };
  let iconly = false;
  const bare = (a, on) => {
    a.classList.toggle("iconly", on);
    navTip(a);
    if (on) a.setAttribute("aria-label", navName(a)); else a.removeAttribute("aria-label");
  };
  links.forEach((a) => { a.classList.remove("spill"); bare(a, false); });
  more.hidden = true;
  label();
  const over = () => nav.scrollWidth > nav.clientWidth + 1;
  // Not room for them all: the labels go first, in that order (the page shown keeps its own
  // longest), each page's icon staying; then, still not room, pages go into More.
  if (over()) {
    const order = [...yielding, ...links.filter((a) => !a.dataset.spill)].sort((a, b) => a.classList.contains("on") - b.classList.contains("on"));
    for (const a of order) { if (!over()) break; bare(a, true); }
  }
  if (over()) {
    iconly = true;
    more.hidden = false;
    label();
    for (const a of yielding) { if (!over()) break; a.classList.add("spill"); label(); }
  }
  more.querySelector(".menuitems").innerHTML = links.filter((a) => a.classList.contains("spill")).map((a) =>
    `<a href="${esc(a.getAttribute("href"))}" class="${a.classList.contains("on") ? "on" : ""}">${navIco(a)}${esc(navName(a))}${
      Number(a.dataset.running) ? `<span class="badge navcount runcount">${esc(a.querySelector(".runcount").textContent)}</span>` : ""}${
      a.querySelector("#actfail:not([hidden])") ? `<span class="badge bad navcount">${esc(a.querySelector("#actfail").textContent)}</span>` : ""}</a>`).join("");
}
// A row's chips that don't fit (.chiplist.fit, beside a name): the name keeps its room, and the
// chips that would be cut are hidden from the end, a "+N" chip in their place (its tooltip names
// them; a click shows them all, on a line of their own, and "less" hides them again).
const chipsOpen = new Set();        // the rows opened (their name's title), kept as the page is drawn again
const chipsKey = (list) => list.parentElement?.getAttribute("title") || "";
function fitChips(list) {
  const more = list.querySelector(".pkmore");
  list.classList.toggle("open", chipsOpen.has(chipsKey(list)));
  const chips = [...list.children].filter((c) => c !== more);
  chips.forEach((c) => { c.hidden = false; });
  if (list.classList.contains("open")) { more.hidden = false; more.dataset.n = ""; more.title = "Show fewer"; return; }
  more.hidden = true;
  if (list.scrollWidth <= list.clientWidth + 1) return;
  more.hidden = false;
  let n = chips.length;
  while (n > 0 && list.scrollWidth > list.clientWidth + 1) chips[--n].hidden = true;
  const gone = chips.slice(n);
  more.dataset.n = `+${gone.length}`;
  more.title = `Also: ${gone.map((c) => c.title || c.textContent).join(", ")} (click to show them)`;
}
const chipsSeen = new WeakSet();
const chipsRo = new ResizeObserver((es) => es.forEach((e) => e.target.querySelectorAll(":scope > .chiplist.fit").forEach(fitChips)));

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  new MutationObserver(() => {
    document.querySelectorAll(".chiplist.fit").forEach((l) => {
      const box = l.parentElement;
      if (!chipsSeen.has(box)) { chipsSeen.add(box); chipsRo.observe(box); }
    });
  }).observe($main, { childList: true, subtree: true });
  document.addEventListener("click", (ev) => {
    const more = ev.target.closest?.(".chiplist.fit > .pkmore");
    if (!more) return;
    ev.preventDefault();
    ev.stopPropagation();
    const k = chipsKey(more.parentElement);
    if (chipsOpen.has(k)) chipsOpen.delete(k); else chipsOpen.add(k);
    fitChips(more.parentElement);
  }, true);
  // The header's height, for what's laid out under it (a blueprint sliding in, narrow).
  new ResizeObserver(() => {
    fitNav();
    document.documentElement.style.setProperty("--toph", `${document.querySelector("header.top").offsetHeight}px`);
  }).observe(document.querySelector("header.top"));
}
