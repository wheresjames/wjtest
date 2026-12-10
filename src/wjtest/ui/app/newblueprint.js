// wjtest's web UI: A new Docker blueprint: an image, and a desktop if wanted. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, onNode, pageHead } from "./screentools.js";
import { acardHtml, afld, arow } from "./addmachine.js";
import { routeLeft, routeNow } from "./routing.js";
import { bpLink } from "./blueprints.js";
import { acStartCard, bpDesktop } from "./addimage.js";

// ---- A new Docker blueprint: an image, and a desktop if wanted ----------------------------------
// nbState.image: a known image ("+": own, as typed); desk: the blueprint its desktop is from.
const nbState = { list: [], details: {}, image: "", own: "", detected: null, desk: "", name: "", named: false };
export async function viewNewBlueprint(adding = false) {
  const me = routeNow();
  const list = (await api("/blueprints")).filter((b) => !b.has_errors && b.kind === "container");
  if (routeLeft(me)) return;
  const st = nbState;
  Object.assign(st, { list, image: "+", own: "", detected: null, tags: null, desk: "", name: "", named: false, preview: null });
  st.back = adding;
  await Promise.all(list.map(async (b) => { st.details[b.name] = await api(`/blueprints/${encodeURIComponent(b.name)}`).catch(() => null); }));
  if (routeLeft(me)) return;
  await nbRender();
  $main.onclick = nbClick;
  state.cleanup.push(() => { $main.onclick = null; });
  state.refresh = () => {};
}
// What's chosen, as a blueprint: {image, det, family, distro, donor, same (a blueprint that's this already), manifest}.
function nbShape() {
  const st = nbState, own = st.image === "+";
  const image = own ? st.own : st.image;
  const det = own && (st.detected?.typed ?? st.detected?.image) === st.own ? st.detected : null;
  const of = own ? [] : st.list.filter((b) => b.source?.image === image);
  const plain = of.find((b) => !bpDesktop(st.details[b.name]));
  const donor = plain || of[0];
  const family = own ? det?.family : donor?.system?.family, distro = own ? det?.distro : donor?.system?.distro;
  const deskOf = st.desk ? st.list.find((b) => b.name === st.desk) : null;
  const same = own ? "" : st.desk ? (deskOf?.source?.image === image ? st.desk : "") : plain?.name || "";
  const profile = donor ? st.details[donor.name]?.manifest?.system?.profile : null;
  const source = { kind: "container", image: det?.image || image, ...(det?.digest ? { digest: det.digest } : {}) };
  const system = { family, ...(distro ? { distro } : {}), ...(profile?.length ? { profile } : {}) };
  const what = det?.name || image;
  const manifest = st.desk ? { blueprint: { extends: st.desk, version: "1", description: `${what} with ${bpDesktop(st.details[st.desk])?.[0] || "a desktop"}.` }, source, system }
    : { blueprint: { version: "1", description: `${what}, no desktop.` }, source, system };
  // Its name to start with: the image's, and its desktop's.
  const stem = (donor && !donor.name.endsWith("-console") && plain ? donor.name : distro || image.split(/[:/@]/).filter(Boolean)[0] || "image").replace(/[^a-z0-9.-]/g, "-");
  let name = `${stem}-${st.desk ? bpDesktop(st.details[st.desk])?.[0] || "desktop" : "console"}`;
  const taken = new Set(st.list.map((b) => b.name));
  const first = name;
  for (let i = 2; taken.has(name); i++) name = `${first}-${i}`;
  return { own, image, det, family, distro, same, manifest, name, ready: !!image && (!own || !!det?.supported) };
}
async function nbRender() {
  const st = nbState, sh = nbShape();
  if (!st.named) st.name = sh.name;
  const images = [...new Set(st.list.filter((b) => b.builtin).map((b) => b.source?.image).filter(Boolean))].sort();
  const desks = st.list.filter((b) => bpDesktop(st.details[b.name]) && b.builtin && (!sh.family || b.system?.family === sh.family || b.name === st.desk));
  const what = (b) => { const [k, d] = bpDesktop(st.details[b.name]); return `${k}: ${(d.description || b.description || "").replace(/\.$/, "")} (as in ${b.name})`; };
  const deskBad = st.desk && sh.family && st.list.find((b) => b.name === st.desk)?.system?.family !== sh.family;
  const back = st.back ? ["machines/docker", "Docker"] : ["blueprints", "Blueprints"], k = st.back ? 1 : 0;
  const det = sh.det;
  $main.innerHTML = `<a class="back" href="${link(back[0])}">← ${back[1]}</a>${pageHead(st.back ? "Add an image" : "New Docker blueprint", { small: onNode() })}<div class="addpage">${st.back ? acStartCard("own") : ""}
    ${acardHtml(1 + k, "Image", "The Docker image it starts from: Debian, Ubuntu, Fedora and EL, openSUSE, Arch or Alpine", `
      <div class="abig"><select id="nb-img"><option value="+"${sh.own ? " selected" : ""}>Any image…</option><optgroup label="Images wjtest's own blueprints use">${images.map((x) => `<option value="${esc(x)}"${x === st.image ? " selected" : ""}>${esc(x)}</option>`).join("")}</optgroup></select></div>
      ${!sh.own ? "" : `<div class="cimg" style="margin-top:12px">${afld("Image", `<input id="nb-own" class="text" value="${esc(st.own)}" list="nb-tags" placeholder="e.g. ubuntu:22.04, fedora:41, registry.example.com/team/base:1" autocomplete="off" spellcheck="false">
          <datalist id="nb-tags">${(st.tags?.tags || []).map((t) => `<option value="${esc(`${st.tags.typed}:${t}`)}">`).join("")}</datalist>`, st.tags?.error ? `its tags: ${esc(st.tags.error)}` : "Check downloads it and reads which Linux it is")}${btn(st.checking ? "Checking…" : "Check", { nbcheck: "1" }, det ? "" : "primary")}</div>
        <div class="ainset">${arow("Found", det ? `<strong>${esc(det.name || det.image)}</strong> <span class="muted">· ${esc(det.family || "an unknown family")}</span>` : '<span class="muted">nothing yet</span>')}</div>
        ${det && !det.supported ? `<p class="anote">${badge("unsupported", "bad")} wjtest can't install on this one (it needs apt, dnf, zypper, pacman or apk)</p>` : ""}`}`)}
    ${acardHtml(2 + k, "Desktop", "What runs on its screen, if anything", `<div class="abig"><select id="nb-desk"><option value="">None</option>${desks.map((b) => `<option value="${esc(b.name)}"${b.name === st.desk ? " selected" : ""}>${esc(what(b))}</option>`).join("")}</select></div>
      ${deskBad ? `<p class="anote">${badge("note", "warn")} That desktop is for ${esc(st.list.find((b) => b.name === st.desk)?.system?.family)}; this image uses ${esc(sh.family)}. Some of its packages may not exist there.</p>` : ""}`)}
    ${sh.same ? `<section class="acard"><p class="acsays">That's <strong>${esc(sh.same)}</strong>, an existing blueprint.</p></section>`
      : acardHtml(3 + k, "Name", st.back ? "Saved as a blueprint, for reuse" : "What it's called", `<div class="afields acfields">${afld("Name", `<input id="nb-name" class="text" autocomplete="off" spellcheck="false" value="${esc(st.name)}">`, "lowercase letters, digits, - and .")}</div>
      <details class="abase"${st.dfOpen ? " open" : ""}><summary>Dockerfile</summary><pre class="log" id="nb-df" data-lang="dockerfile"># …</pre></details>`)}
    <div class="afoot"><div class="afootinfo"><span class="muted">${sh.same ? "" : st.back ? "Nothing is built yet: next come its environment and alias." : "Saved under Custom. Nothing is built yet."}</span></div><div class="afootbtns">${sh.same ? btn(st.back ? `Use ${sh.same}` : `Open ${sh.same}`, { nbuse: sh.same }, "primary") : `<button type="button" class="primary" data-nbsave="1"${sh.ready ? "" : " disabled"}>${st.back ? "Save and continue" : "Save blueprint"}</button>`}</div></div></div>`;
  document.getElementById("nb-img").addEventListener("change", (ev) => {
    st.image = ev.target.value;
    // The same desktop on the new image's own kind of Linux, else none.
    const fam = nbShape().family, cur = st.list.find((b) => b.name === st.desk);
    if (cur && fam && cur.system?.family !== fam) {
      const key = bpDesktop(st.details[st.desk])[0];
      st.desk = st.list.find((b) => b.builtin && b.system?.family === fam && bpDesktop(st.details[b.name])?.[0] === key)?.name || "";
    }
    nbRender();
  });
  document.getElementById("nb-desk").addEventListener("change", (ev) => { st.desk = ev.target.value; nbRender(); });
  document.getElementById("nb-own")?.addEventListener("change", (ev) => { st.own = ev.target.value.trim(); nbTags(); });
  document.getElementById("nb-name")?.addEventListener("input", (ev) => { st.name = ev.target.value.trim(); st.named = !!st.name; });
  $main.querySelector("details.abase")?.addEventListener("toggle", (ev) => { st.dfOpen = ev.target.open; if (st.dfOpen) nbPreview(); });
  if (st.dfOpen) nbPreview();
}
async function nbPreview() {
  const pre = document.getElementById("nb-df"), sh = nbShape();
  if (!pre) return;
  let text = "# check the image first";
  if (sh.ready) {
    try { text = (await api("/blueprints/preview", { method: "POST", body: { name: nbState.name, manifest: sh.manifest } })).dockerfile; }
    catch (e) { text = `# ${e.message}`; }
  }
  if (pre.isConnected) pre.outerHTML = `<pre class="log" id="nb-df" data-lang="dockerfile">${esc(text)}</pre>`;
}
// A repository's tags, once one is entered (not while typing: nothing goes to a registry for
// a half-typed name), as the image field's suggestions.
async function nbTags() {
  const st = nbState;
  const typed = st.own.replace(/@.*$/, "").replace(/:([^/:]*)$/, "");
  if (!typed || st.tags?.typed === typed) return;
  st.tags = { typed, tags: [] };
  try {
    const r = await api(`/docker/tags?repo=${encodeURIComponent(typed)}`);
    if (st.tags?.typed === typed) st.tags = { typed, repo: r.repo, tags: r.tags };
  } catch (e) { if (st.tags?.typed === typed) st.tags = { typed, tags: [], error: e.message }; }
  const dl = document.getElementById("nb-tags");
  if (dl) dl.innerHTML = st.tags.tags.map((t) => `<option value="${esc(`${st.tags.typed}:${t}`)}">`).join("");
}
async function nbClick(ev) {
  const b = ev.target.closest("button");
  if (!b) return;
  const st = nbState;
  if (b.dataset.acstart === "bp") { location.hash = link("addcontainer"); return; }
  if (b.dataset.nbcheck) {
    st.own = document.getElementById("nb-own").value.trim();
    if (!st.own) return;
    st.checking = true;
    await nbRender();
    try { st.detected = await api("/blueprints/container-source", { method: "POST", body: { image: st.own } }); } catch (e) { toast(e.message, true); }
    st.checking = false;
    await nbRender();
    return;
  }
  const done = (name) => { location.hash = st.back ? link(`addcontainer/${encodeURIComponent(name)}`) : bpLink(name); };
  if (b.dataset.nbuse) { done(b.dataset.nbuse); return; }
  if (!b.dataset.nbsave) return;
  try {
    const sh = nbShape();
    if (!/^[a-z0-9][a-z0-9.-]{0,47}$/.test(st.name)) throw new Error("Name: lowercase letters, digits, - and .");
    if (st.list.some((x) => x.name === st.name)) throw new Error(`There's already a blueprint ${st.name}. Choose another name.`);
    await api(`/blueprints/${encodeURIComponent(st.name)}`, { method: "PUT", body: { manifest: sh.manifest } });
    toast(`${st.name} saved`);
    done(st.name);
  } catch (e) { toast(e.message, true); }
}
