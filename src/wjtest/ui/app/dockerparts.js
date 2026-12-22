// wjtest's web UI: The Docker page's parts: Reclaimable, trees, wiring, a target's network access. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { btn, guardBtn, holdBtn, infoTip } from "./screentools.js";
import { ago, foldBtn, foldOpen, kindTag, menuSep, treePrefix, wireFolds } from "./views.js";
import { followBuilds, menu } from "./hardware.js";
import { DCARD, DCARD_END } from "./docker.js";
import { browseContainer, containerAdded, otherLogs } from "./start.js";
import { adminThere, imageDetailBtn, imageLink } from "./containers.js";
import { dialog } from "./workbench.js";
import { sizeTxt } from "./disks.js";
import { refreshSoon } from "./theme.js";

// An image row's first cell (the Docker cards' tr.sub) as one line in a box of its own, so
// the tree line, kind and badges keep their room and the name and id give way (app.css
// .cname); the cell stays a table cell, lined up with the rest of its row.
export const cnameWrap = (html) => html.replace(/(<tr class="sub[^"]*"[^>]*>\s*)<td>([\s\S]*?)<\/td>/g, '$1<td><div class="cname">$2</div></td>');

// The Docker page's Reclaimable card: wjtest's untagged images nothing uses (older bases,
// setups and project images rebuilds and removals left behind), each with Remove, and
// Docker's build cache with Clear. Everything a Clean up would touch, in sight first.
// A run image by its whole name: wjtest-run:<tag>, wjtest-<target>:<tag>.
const runImageRemoval = (name) => { const [repo, tag] = name.split(":"); return `DELETE /containers/${repo.slice("wjtest-".length)}/images/${tag}`; };
export function reclaimCard(unused, cache) {
  if (!unused.length && !cache?.size) return "";
  const lines = [];
  const total = unused.reduce((a, x) => a + x.size, 0);
  const lastU = !cache?.size;
  lines.push(`<tr class="sub d1"><td><span class="ctree">${lastU ? "└" : "├"}</span> <strong>Unused images</strong></td>
    <td>${unused.length ? sizeTxt(total) : ""}</td>
    <td class="muted">${unused.length ? `${unused.length} image${unused.length === 1 ? "" : "s"} of wjtest's that nothing uses` : "none: nothing a rebuild left behind"}</td>
    <td class="acts"><div class="row">${unused.filter((x) => !x.layer).length > 1 ? guardBtn("Remove all", { act: "/docker/unused/clean", label: "remove the unused images", reload: "1",
      title: "The untagged images; tools and saved layers nothing uses are removed one by one",
      confirm: `Remove all ${unused.filter((x) => !x.layer).length} unused untagged images (they share layers, so up to ${sizeTxt(unused.filter((x) => !x.layer).reduce((a, x) => a + x.size, 0))} is freed)?` }) : ""}</div></td></tr>`);
  unused.forEach((x, i) => lines.push(`<tr class="sub d2"><td><span class="ctree">${i === unused.length - 1 ? "└" : "├"}</span>
      ${kindTag(x.what === "project" || x.what === "run" ? "layer" : x.what, x.what)} ${imageLink(x.full, `<span class="mono">${esc(x.what === "run" ? x.name : x.id)}</span>`)} <span class="muted">${esc(x.target || "")}${x.project ? ` · ${esc(x.project)}` : ""}</span></td>
    <td>${sizeTxt(x.size)} <span class="muted">· ${x.created ? ago(typeof x.created === "number" ? x.created : Date.parse(x.created) / 1000) : ""}</span></td>
    <td class="muted">${x.layer ? (x.what === "tools" ? `a tools layer nothing uses${x.toolsets?.length ? ` (${esc(x.toolsets.join(", "))})` : ""}` : x.what === "run" ? (x.last ? `last used ${ago(x.last)} (${esc(x.use)})` : "no use recorded") : "a saved layer nothing uses")
      : x.what === "base" ? "an older base" : x.what === "project" ? "an older project image" : "an older setup"}</td>
    <td class="acts"><div class="row">${menu([imageDetailBtn(x.full), menuSep, (x.what === "tweak" ? holdBtn : guardBtn)("Remove", { act: x.what === "run" ? runImageRemoval(x.tag) : x.layer ? `DELETE /docker/layers/${x.id}` : `DELETE /docker/unused/${x.id}`, label: `remove ${x.id}`, reload: "1",
      confirm: `Remove the unused ${x.layer ? (x.what === "tools" ? "tools layer" : x.what === "run" ? "run image" : "saved layer") : "image"} ${x.what === "run" ? `${x.name} (${x.tag})` : `${x.id} (${x.target} ${x.what})`}?` })])}</div></td></tr>`));
  if (cache?.size) {
    lines.push(`<tr class="sub d1"><td><span class="ctree">└</span> <strong>Build cache</strong> <span class="muted">Docker's</span></td>
      <td>${sizeTxt(cache.size)}</td>
      <td class="muted">${sizeTxt(cache.reclaimable)} of it held by no image · ${cache.count} entries · every project's on this computer, not only wjtest's</td>
      <td class="acts"><div class="row">${cache.reclaimable ? guardBtn("Clear unused", { act: "/docker/buildcache/prune", label: "clear Docker's unused build cache", reload: "1",
        confirm: `Clear the build cache no image holds (${sizeTxt(cache.reclaimable)})? Builds that would have used it take longer.` }) : ""}${menu([guardBtn("Clear all", {
        act: "/docker/buildcache/prune?all=1", label: "clear Docker's build cache", reload: "1",
        confirm: `Clear Docker's whole build cache (${sizeTxt(cache.size)}), every project's? The next build of each image starts from scratch.` })])}</div></td></tr>`);
  }
  const open = foldOpen("wjtest.containerOpen", "reclaim", null, true, 3);
  return cnameWrap(`${DCARD}<tbody class="cgroup${open ? "" : " folded"}" id="reclaim"><tr class="cdesk"><td>${foldBtn("reclaim", open)}<strong>Reclaimable</strong> ${infoTip("<p>Space Docker keeps that no image on the Images tab needs: wjtest's images that nothing uses (a run's after 14 days), and Docker's build cache. Nothing here is removed until requested.</p>")}</td>
    <td>${sizeTxt(total + (cache?.reclaimable || 0))}</td><td class="muted">can be freed</td><td class="acts"></td></tr>${lines.join("")}</tbody>${DCARD_END}`);
}

// The Docker cards' trees drawn as the machines' disk trees (treePrefix): lines that run the
// rows' whole height, joined from row to row, a │ for each ancestor with more below it. Each
// row is written knowing only its depth (d1, d2, …), so the lines are worked out here from the
// depths of the rows after it.
function ctreeLines(root) {
  root.querySelectorAll("tbody.cgroup").forEach((tb) => {
    const rows = [...tb.children].filter((tr) => tr.classList.contains("sub"));
    const depth = rows.map((tr) => Number((tr.className.match(/\bd(\d+)\b/) || [0, 1])[1]));
    // More at level k below row i: a later row at that depth before the tree leaves it.
    const more = (i, k) => {
      for (let j = i + 1; j < rows.length; j++) {
        if (depth[j] < k) return false;
        if (depth[j] === k) return true;
      }
      return false;
    };
    rows.forEach((tr, i) => {
      const cell = tr.querySelector(".ctree");
      if (!cell) return;
      const d = depth[i];
      tr.style.setProperty("--d", d);
      cell.innerHTML = treePrefix(Array.from({ length: d - 1 }, (_, k) => more(i, k + 1)), !more(i, d));
    });
  });
}

// What Docker's cards and lists need wired (the Docker section's and the Dashboard's).
export function wireDocker() {
  wireFolds("wjtest.containerOpen", ".cgroup");
  // Another computer's: wjtest's images are anyone's to look into, its containers its admins'
  // (to look into and act on), containers that aren't wjtest's its own user's. What the daemon
  // would refuse shows, disabled, saying so.
  if (state.where) {
    const admin = adminThere();
    $main.querySelectorAll('button[data-cbrowse="other"], button[data-ologs], button[data-oact]').forEach((b) => {
      b.disabled = true;
      b.title = `Only on ${state.where} itself: it isn't one of wjtest's containers`;
    });
    if (!admin) {
      $main.querySelectorAll("button[data-cbrowse][data-container], button[data-dact]").forEach((b) => {
        b.disabled = true;
        b.title = `${state.where}'s containers are for computers with control of it`;
      });
    }
  }
  ctreeLines($main);
  // An image row's whole first line (its name, its id, its state) as its tooltip: the id and
  // the name give way to the badges when the column is narrow (app.css .cname).
  $main.querySelectorAll(".dtable .cname").forEach((c) => {
    const line = c.textContent.replace(/\s+/g, " ").trim().replace(/^[└├│ ]+/, "");
    c.title = line;
    c.querySelectorAll(".linkish[title='details']").forEach((x) => { x.title = `${line} (details)`; });
  });
  followBuilds();
  const det = $main.querySelector("details.others");
  det?.addEventListener("toggle", () => { try { localStorage.setItem("wjtest.othersOpen", det.open ? "1" : ""); } catch (_) { /* private mode */ } });
  $main.querySelectorAll("[data-cbrowse]").forEach((b) => b.addEventListener("click", () => browseContainer(b.dataset)));
  $main.querySelectorAll("[data-addcontainer]").forEach((b) => b.addEventListener("click", () => { location.hash = link("addcontainer"); }));
  $main.querySelectorAll("[data-cnetwork]").forEach((b) => b.addEventListener("click", () => containerNetwork(b.dataset.cnetwork, b.dataset.on === "1")));
  $main.querySelectorAll("[data-ologs]").forEach((b) => b.addEventListener("click", () => otherLogs(b.dataset.ologs)));
  $main.querySelectorAll("[data-oact]").forEach((b) => b.addEventListener("click", async () => {
    const { oact: action, name } = b.dataset;
    try {
      await api(`/containers/other/${encodeURIComponent(name)}/${action}`, { method: "POST" });
      toast(`${name}: ${{ start: "started", stop: "stopped", restart: "restarted", pause: "paused", unpause: "resumed" }[action]}`);
      refreshSoon(0);
    } catch (err) { toast(err.message, true); }
  }));
  $main.querySelectorAll("[data-cadded]").forEach((b) => b.addEventListener("click", () => containerAdded(b.dataset.cadded, b.dataset.image)));
}

// A container target's network access: allowed, or its containers start with --network none
// (its images are still built with the network: packages come from it).
async function containerNetwork(target, on) {
  const opt = (v, label) => `<label class="opt"><input type="radio" name="network" value="${v}"${(v === "on") === on ? " checked" : ""}><span>${label}</span></label>`;
  const f = await dialog(`Network access of ${target}`, `<div class="opts">${opt("on", "Allowed")}${opt("off", "Blocked")}</div>
    <p class="muted">Applied to containers started from now on. ${infoTip("Image builds are not affected.")}</p>`,
  { submit: "Save" });
  if (!f) return;
  try {
    const r = await api(`/containers/${encodeURIComponent(target)}`, { method: "PATCH", body: { network: f.network !== "off" } });
    toast(`${target}: network ${r.network ? "allowed" : "blocked"} for its containers`);
    refreshSoon(0);
  } catch (e) { toast(e.message, true); }
}
// A container target to build: the ones not built yet, each with what it is.
// New run, in Activity: a run's form, filled in from a past run or a
// recipe to edit and start again. wjtestd starts runs from a git repository itself (containers
// and VMs); one from a directory starts in a terminal, with the command line shown under the form.
//   #/runs  #/runs/on/<target>  #/runs/edit/<run>  #/runs/recipe/<name>  #/runs/recipes (the list)
// New run… in a machine's or a container target's menu: the form, that target ticked.
export const newRunItem = (target) => btn("Start with…", { href: link(`start/on/${encodeURIComponent(target)}`),
  title: `Test something on ${target}: build and test a repository, open one in a terminal, a web page in its browser` });
export const shq = (x) => (/^[\w@%+=:,./-]+$/.test(x) ? x : `'${String(x).replace(/'/g, "'\\''")}'`);
export const listOf = (text) => String(text || "").split(/[\n,]+/).map((x) => x.trim()).filter(Boolean);
