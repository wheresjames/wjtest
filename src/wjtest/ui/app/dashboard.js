// wjtest's web UI: Machines › Dashboard (this computer's and the lab's), and one engine's machines. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, menuOpen, toast } from "./helpers.js";
import { badge, btn, dur, left, memBar, memInfo, memMeter, onNode, pageHead, updateHoldBtn, whereLink } from "./screentools.js";
import { guestRows, leftoverMachinesCard, progHtml, stableOrder, wireFolds } from "./views.js";
import { followBuilds, physicalCards, wirePhysical } from "./hardware.js";
import { compIco, ENGINE_STATE, engineHidden, engineOf, engineSwitches, HUB, hubComputers, hubMark, hubUnavailable, machIco, sico } from "./machines.js";
import { dockerCards } from "./docker.js";
import { wireDocker } from "./dockerparts.js";
import { runDur } from "./start.js";
import { actHm } from "./activity.js";
import { knowAdmin } from "./containers.js";
import { labNote, labSeen } from "./labactivity.js";
import { apart, groupFold } from "./groups.js";
import { netChip, netsLoad } from "./networks.js";
import { routeLeft, routeNow } from "./routing.js";
import { refreshSoon } from "./theme.js";
import { hostScreenUseful } from "./hostscreen.js";

// Machines › Dashboard: what's in use now, from every engine: VMs running, building or queued for,
// Docker targets running a container or building, real computers held or testing. The same cards
// as their sections.
// The dashboards' Update all: each outdated machine and container target of a computer (built,
// not being built, its engine usable), with what its own Update button would do: the setup alone
// on a current base, else a fresh base and the setup on it. The jobs queue in the build pool.
// A machine whose base is installed by a person (set up by hand, or kept as it is): a fresh base
// waits on its install screen for them, up to a day. Not for a bulk update: its own Update
// button. Its setup alone (over SSH) needs nobody.
export const needsPerson = (g) => g.base_outdated && ["bootstrap", "plain"].includes(g.install);
function outdatedOf(t, c, engs) {
  const ok = (k) => !engs?.[k] || (engs[k].enabled && engs[k].state === "ok");
  const vms = (t?.vms || []).filter((g) => !g.physical && g.image && !g.busy.length && (g.setup_outdated || g.base_outdated) && ok(engineOf(g)))
    .map((g) => ({ name: g.guest, path: `/images/${g.guest}/${g.base_outdated ? "update" : "setup"}`, ...(needsPerson(g) ? { by_hand: true } : {}) }));
  const cs = ok("docker") ? (c?.targets || []).filter((x) => x.built && !x.building && (x.setup_outdated || x.base_outdated))
    .map((x) => ({ name: x.target, path: `/containers/${x.target}/${x.base_outdated ? "update" : "setup"}` })) : [];
  return [...vms, ...cs];
}
// What the dashboard on screen would update: [{w (its computer), name, path}].
let dashOutdated = [];
function updateAllBtn(lab = false) {
  const each = dashOutdated.filter((x) => !x.by_hand), hand = dashOutdated.filter((x) => x.by_hand);
  const n = each.length;
  if (!n) return "";
  const nm = (x) => (lab ? `${x.name} (${x.w || state.info?.name || "this computer"})` : x.name);
  return updateHoldBtn(`Update all (${n})`, { updall: "1",
    title: `Bring what's outdated up to date: ${each.map(nm).join(", ")}. Each is queued as a build job, as its own Update button does; ` +
      "running VMs and containers keep theirs until reset." +
      (hand.length ? ` Not ${hand.map(nm).join(", ")}: set up by hand, a new base waits on its install screen for manual setup (its own Update button).` : "") });
}
export async function updateAll() {
  const list = dashOutdated.filter((x) => !x.by_hand);
  if (!list.length) return;
  const fails = [];
  for (const x of list) {
    try { await api(x.path, { method: "POST", where: x.w }); } catch (e) { fails.push(`${x.name}${x.w ? ` on ${x.w}` : ""}: ${e.message}`); }
  }
  const done = list.length - fails.length;
  if (done) toast(`${done} update${done === 1 ? "" : "s"} queued`);
  if (fails.length) toast(fails.join("; "), true);
  refreshSoon(0);
}
export async function viewDashboard(t, engs) {
  state.targets = t;
  const me = routeNow();
  const [c, runs, st] = await Promise.all([api("/containers").catch(() => null), api("/runs?limit=300").catch(() => []), api("/status").catch(() => null), knowAdmin()]);
  // Android devices running on the computer itself: its Physical card, its environments' tree
  // with them (as on Physical).
  const hostEnvs = st?.devices?.length ? await api("/hostenvs").catch(() => null) : null;
  if (routeLeft(me)) return;            // another page was asked for meanwhile
  const cmds = (st?.activity || []).map((a) => `${esc(a.label)}${a.user ? ` (${esc(a.user)})` : ""}, since ${actHm(a.since)}`).join(" · ");
  const vms = t.vms.filter((g) => !g.physical && (g.instances.some((i) => i.running) || g.busy.length || (g.queued || []).length));
  const dock = c ? dockerCards(c, true) : { html: "", shown: [] };
  const phys = physicalCards(t, runs, true, hostEnvs, (st?.devices || []).length);
  dashOutdated = outdatedOf(t, c, engs).map((x) => ({ w: state.where, ...x }));
  const macs = t.vms.some((g) => engineOf(g) === "applevirt") && engs.applevirt?.state === "ok";
  const where = state.where || "this computer";
  // Its own desktop and a shell on it (Running): the screen only where there's one to see from here.
  const open = [state.where || hostScreenUseful() ? btn("Screen", { href: link("running/screen"), title: `${where}'s own desktop` }) : "",
    btn("Terminal", { href: link("running/terminal"), title: `A shell on ${where}` })].join("");
  // In groups that wrap whole (the meter with its label, the buttons together) on a narrow window.
  const facts = `<span class="dashfacts"><span class="dashmem">${memMeter(t)}</span>${macs ? `<span class="muted dashmacs">macOS VMs: ${slotsText(t, engs.applevirt)}</span>` : ""}</span>
    <span class="dashopen">${updateAllBtn()}${open}</span>`;
  const any = vms.length || dock.shown.length || dock.html || phys.n;
  // What can't be used here, in a line: the sections say more.
  const notUsable = HUB.slice(1).map(([k, l]) => [engs[k], l, k]).filter(([e]) => e && (!e.enabled || e.state !== "ok") && !engineHidden(e))
    .map(([e, l, k]) => `<a href="${link(`machines/${k}`)}">${esc(l)}</a> ${e.state === "unsupported" ? "can't run here" : !e.enabled ? "is turned off" : ENGINE_STATE[e.state] === "not installed" ? "isn't installed" : `: ${ENGINE_STATE[e.state]}`}`);
  $main.innerHTML = `${pageHead("Dashboard", { small: onNode(), info: "<p>What's in use now on this computer: VMs running, building or waiting, containers, and real computers being tested. Each engine's section lists all its machines.</p>", acts: facts })}
    ${cmds ? `<p class="asmall">${badge("running", "run")} In a terminal: ${cmds}</p>` : ""}
    ${any ? `<div class="mcards">${vms.map(guestRows).join("")}${dock.html}${phys.html}</div>`
      : `<div class="panel empty">Nothing in use right now.<br><span class="muted">${HUB.slice(1).filter(([k]) => !hubMark(engs[k])).map(([k, l]) => `<a href="${link(`machines/${k}`)}">${esc(l)}</a>`).join(" · ")}</span></div>`}
    ${notUsable.length ? `<p class="muted asmall" style="margin-top:12px">${notUsable.join(" · ")}.</p>` : ""}`;
  wireFolds("wjtest.machineOpen", ".mcard:not(.dcard)");
  wireDocker();
  wirePhysical(phys.phys);
  $main.querySelectorAll(".lrow.disk .what").forEach((w) => { if (!w.title) w.title = w.textContent.replace(/\s+/g, " ").trim(); });
}

// A computer's head in the lab's lists (Machines › Dashboard, Running's Overview): the same
// columns on every line, so they read down: its name, CPU, the memory its VMs and containers
// take (of what wjtest may use there), its macOS VM slots, whether something's in use, links.
// o: {where, cpu, t (its /targets: memory, machines), n (in use), down, error, links}.
export function labHead(o) {
  const w = o.where, t = o.t;
  const meter = (label, pct, text, tip, cls) => `<span class="lh-meter ${cls}" title="${esc(tip)}"><span class="lh-label">${label}</span>
      <span class="mbar"><i style="width:${Math.max(0, Math.min(100, Math.round(pct)))}%"></i></span><span class="lh-val">${text}</span></span>`;
  const macs = t && (t.vms || []).some((g) => engineOf(g) === "applevirt");
  const status = o.down ? badge("unreachable", "bad") : o.n ? badge(`${o.n} in use`, "live") : badge("idle", "");
  return `<div class="labhead" data-rhead="${esc(w)}">
    <span class="lh-name">${compIco(w)}<strong>${esc(w || state.info?.name || "this computer")}</strong>${w ? "" : '<span class="lh-here">this computer</span>'}</span>
    ${o.down ? `<span class="lh-err muted">${esc(o.error || "it doesn't answer")}</span>`
      : `${meter("CPU", o.cpu ?? 0, o.cpu != null ? `${Math.round(o.cpu)}%` : "–", "The computer's CPU use", "lh-cpu")}
        <span class="lh-meter lh-mem"><span class="lh-label">Memory</span>${memBar(t)}<span class="lh-val">${esc(memInfo(t).short)}</span></span>
        <span class="lh-extra" title="${macs ? "Apple's licence: two macOS VMs at once on a Mac" : ""}">${macs ? `macOS ${slotsText(t, o.applevirt)}` : ""}</span>`}
    <span class="lh-state">${status}</span><span class="lh-br"></span>
    <span class="lh-links">${o.links || ""}</span></div>`;
}
// A computer with nothing in use, in the lab's lists: a line under its head saying so.
export const idleLine = (text = "Idle: no VMs, containers, builds or tests running") =>
  `<div class="ldrow ldidle"><span class="muted">${text}</span></div>`;
export const labLinks = (w, page) => [w || hostScreenUseful() ? `<a href="${whereLink(w, "running/screen")}" title="Its own desktop">screen</a>` : "",
  `<a href="${whereLink(w, "running/terminal")}" title="A shell on it (its own UI here, its admins elsewhere)">terminal</a>`,
  page === "running" ? `<a href="${w ? `#/@${encodeURIComponent(w)}/` : "#/machines/dashboard"}" title="Its own dashboard, with its actions">machines</a>`
    : `<a href="${whereLink(w, "running")}" title="Running: what runs, with previews">running</a>`].filter(Boolean).join(" · ");

// Machines › Dashboard with nodes: what's in use on every computer of the lab, a section each
// (its load, memory and macOS slots; its VMs running, builds, leases waiting, containers and
// tests), each line linking to the machine's tab in Running or its job. A summary: a
// computer's actions are on its own dashboard (its name).
export async function viewLabDashboard() {
  const me = routeNow();
  const draw = async () => {
    [st] = await Promise.all([api("/status?lab=1", { local: true }).catch(() => null), netsLoad()]);
    labNote(st);
    rows = { "": { ok: true, ...(st?.resources || {}), tests: st?.tests || [], devices: st?.devices || [], items: { builds: st?.builds || [] } } };
    for (const r of st?.lab || []) if (r.kind === "node") rows[r.name] = r;
    const comps = hubComputers();
    // Each computer on its own: the page drawn as soon as this computer has answered, the others
    // added as each does (one slow to answer holds up only its own section: "asking…" meanwhile).
    // Drawn again: each computer's last answer until its new one comes ("asking…" only before its first).
    got = comps.map((w) => last[w] || { w, waiting: true });
    const mineNow = got;                     // a newer drawing's got replaces this one's: its answers go only here
    const asked = comps.map((w, i) => (rows[w] && rows[w].ok === false ? Promise.resolve({ w, down: true })
      : Promise.all([api("/targets", { where: w }).catch(() => null), api("/containers", { where: w }).catch(() => null),
        api("/engines", { where: w }).catch(() => null)]).then(([t, c, e]) => ({ w, t, c, e: Object.fromEntries((e || []).map((x) => [x.id, x])) })))
      .then((x) => { mineNow[i] = x; last[w] = x; }));
    const first = comps.indexOf("");
    await (first >= 0 ? asked[first] : Promise.race(asked));
    if (routeLeft(me)) return;
    // One drawing at a time, each from what's come so far.
    let queue = Promise.resolve();
    const again = () => (queue = queue.then(() => (routeLeft(me) ? null : paint())));
    asked.forEach((a) => a.then(again));
    await again();
  };
  // The page from what's come so far: each computer's section, or "asking…" for one still answering.
  let st = null, rows = {}, got = [];
  const last = {};                          // each computer's latest answer, for the next drawing
  const paint = async () => {
    // Each running build's progress: its job's latest line, and how far (a download's percent,
    // else one its line says: "installing macOS: 45%").
    const runningBuilds = got.filter((x) => !x.down && x.t).flatMap(({ w, t, c }) => [
      ...(t.vms || []).flatMap((g) => (g.building || []).filter((b) => b.state === "running").map((b) => [w, b.id])),
      ...(c?.targets || []).filter((y) => y.building && y.build_state !== "queued").map((y) => [w, y.building])]);
    const jobProg = Object.fromEntries(await Promise.all(runningBuilds.map(([w, id]) =>
      api(`/jobs/${encodeURIComponent(id)}/status`, { where: w, quiet: true }).then((j) => [id, j], () => [id, null]))));
    if (routeLeft(me)) return;
    const progOf = (id) => {
      const j = jobProg[id];
      if (!j || !j.line) return "";
      const pct = j.progress ?? (/(\d{1,3})%/.exec(j.line) ? Number(/(\d{1,3})%/.exec(j.line)[1]) : null);
      return progHtml({ progress: pct, status: j.line.replace(/^==> /, "") });
    };
    const phys = (st?.lab || []).filter((r) => r.kind === "physical");
    dashOutdated = got.filter((x) => !x.down && x.t).flatMap(({ w, t, c, e }) => outdatedOf(t, c, e).map((x) => ({ w, ...x })));
    const line = (badgeHtml, what, href, facts, ico = "", net = "") => `<div class="ldrow">${ico}${badgeHtml}${href ? `<a href="${href}"><strong>${what}</strong></a>` : `<strong>${what}</strong>`}${net}<span class="muted">${facts}</span></div>`;
    const section = ({ w, t, c, e, down, waiting }) => {
      const row = rows[w] || {};
      const name = w || `${state.info?.name || "this computer"} (this computer)`;
      if (waiting) return `<section class="rcomp ldcomp idle"><div class="rchead"><strong>${esc(name)}</strong><span class="muted asmall"> asking…</span></div></section>`;
      const head = (n) => labHead({ where: w, cpu: row.cpu, t, applevirt: e?.applevirt, n, down: down || !t, error: row.error, links: labLinks(w, "machines") });
      if (down || !t) return `<section class="rcomp ldcomp idle">${head(0)}</section>`;
      const out = [];
      for (const g of t.vms || []) {
        for (const i of (g.instances || []).filter((x) => x.running)) {
          const who = i.lease?.user || i.owner || "";
          out.push(line(i.hold ? badge(i.hold.label, "run") : badge("running", "live"), esc(`${g.guest}/${i.instance}`),
            whereLink(w, `running/vm/${encodeURIComponent(g.guest)}/${encodeURIComponent(i.instance)}`),
            [who ? esc(who) : "", i.uptime_s != null ? `up ${dur(i.uptime_s)}` : "", i.lease && !i.lease.kept ? esc(left(i.lease)) : "", i.hold && i.progress ? progHtml(i.progress) : ""].filter(Boolean).join(" · "), machIco(g), netChip(w, i.ref)));
        }
        for (const b of g.building || []) {
          out.push(line(b.state === "queued" ? badge("waiting", "warn") : badge("building", "run"), esc(`${g.guest}`), whereLink(w, `job/${encodeURIComponent(b.id)}`),
            `${esc(b.action)}${b.state === "queued" ? (b.note ? ` · ${esc(b.note)}` : " · for its turn") : b.started ? ` · ${runDur(Date.now() / 1000 - b.started)}` : ""}${b.state === "queued" ? "" : progOf(b.id)}`, machIco(g)));
        }
        if ((g.queued || []).length) {
          out.push(line(badge("waiting", "warn"), esc(g.guest), whereLink(w, ""), `${g.queued.length} lease${g.queued.length === 1 ? "" : "s"} waiting for memory or a slot`, machIco(g)));
        }
      }
      // A test's containers (wjtest test): the test on their lines, as on a VM's, not a line of its own.
      const { rest, groups } = apart(c?.running || []);
      groups.filter((g) => g.up).forEach((g) => out.push(groupFold(w, g)));
      const ctrs = rest.filter((y) => y.up && !y.name.startsWith("wjtest-browse-"));
      const testOf = (x) => (row.tests || []).find((y) => x.target && y.ref === x.target);
      for (const x of ctrs) {
        const tx = testOf(x);
        out.push(line(tx ? badge("testing", "run") : badge("container", "live"), esc(x.name), whereLink(w, `running/container/${encodeURIComponent(x.name)}`),
          [tx?.label ? (tx.run ? `<a href="${esc(whereLink(w, `run/${encodeURIComponent(tx.run)}`))}" title="The test's run: its log, live, and its report">${esc(tx.label)}</a>` : esc(tx.label)) : "",
            tx?.user ? esc(tx.user) : "", esc(String(x.image || "")), `up ${esc(String(x.since || "").replace(/ ago$/, ""))}`,
            tx && (tx.progress != null || tx.status) ? progHtml({ progress: tx.progress, status: tx.status }) : ""].filter(Boolean).join(" · "), sico("docker"), netChip(w, x.name)));
      }
      const ctrTargets = new Set(ctrs.map((x) => x.target).filter(Boolean));
      for (const x of (c?.targets || []).filter((y) => y.building)) {
        // Queued: waiting for a place among the builds (as many at once as the computer allows).
        const waiting = x.build_state === "queued";
        out.push(line(waiting ? badge("waiting", "warn") : badge("building", "run"), esc(`${x.target} (Docker)`), whereLink(w, `job/${encodeURIComponent(x.building)}`),
          waiting ? esc(x.build_note || "for its turn") : `its image${progOf(x.building)}`));
      }
      // The other builds the computer has (as its widget lists them): environments' layers (a
      // job, or a hold of a CLI's), and what isn't a machine's image or a Docker target's above.
      const shownJobs = new Set([...(t.vms || []).flatMap((g) => (g.building || []).map((b) => b.id)),
        ...(c?.targets || []).filter((y) => y.building).map((y) => y.building)]);
      for (const b of (row.items?.builds || []).filter((y) => !y.id || !shownJobs.has(y.id))) {
        const waiting = b.state === "queued";
        out.push(line(waiting ? badge("waiting", "warn") : badge("building", "run"), esc(String(b.title || b.ref || "").replace(/^building /, "")),
          b.id ? whereLink(w, `job/${encodeURIComponent(b.id)}`) : "",
          [b.user ? esc(b.user) : "", waiting ? esc(b.status || "for its turn") : b.since ? runDur(Date.now() / 1000 - b.since) : "",
            !waiting && (b.progress != null || b.status) ? progHtml({ progress: b.progress, status: String(b.status || "").replace(/^==> /, "") }) : ""].filter(Boolean).join(" · "), sico("build")));
      }
      const vmRefs = new Set((t.vms || []).flatMap((g) => (g.instances || []).filter((i) => i.running).map((i) => i.ref)));
      for (const x of (row.tests || []).filter((y) => !vmRefs.has(y.ref) && !ctrTargets.has(y.ref))) {
        // A run on the computer itself (kind host): "for" the paired computer whose it is.
        out.push(line(badge(x.kind === "host" ? "running" : "testing", "run"), esc(x.ref), x.run ? whereLink(w, `run/${encodeURIComponent(x.run)}`) : "",
          [esc(x.label || ""), x.for ? `for ${esc(x.for)}` : x.user ? esc(x.user) : "", x.progress != null || x.status ? progHtml({ progress: x.progress, status: x.status }) : ""].filter(Boolean).join(" · "),
          sico(x.kind === "host" ? "physical" : "check")));
      }
      // Its Android devices (on the computer itself): each to its screen on Running.
      for (const d of row.devices || []) {
        out.push(line(badge("running", "live"), esc(`${d.kept || d.device} ${d.serial}`), whereLink(w, `running/device/${encodeURIComponent(d.serial)}`),
          [d.kept ? `kept as ${esc(d.kept)}` : "", d.holder ? esc(d.holder) : "", d.started ? `up ${dur(Date.now() / 1000 - d.started)}` : "", d.window ? "with a window" : "headless"]
            .filter(Boolean).join(" · "), sico("mobile")));
      }
      // Nothing in use: a line that says so (the box isn't a mystery while it's empty), below.
      // In use: the count every badge shows (its sidebar's), else its lines.
      const busy = out.length ? labSeen.per[w] || out.length : 0;
      if (!out.length) out.push(idleLine());
      return `<section class="rcomp ldcomp">${head(busy)}${out.join("")}</section>`;
    };
    const physHtml = phys.length ? `<section class="rcomp ldcomp"><div class="rchead"><strong>Physical machines</strong></div>
      ${phys.map((p) => ((p.tests || []).length ? p.tests.map((x) => line(badge("testing", "run"), esc(p.name), "", [esc(x.label || ""), x.user ? esc(x.user) : "", x.progress != null || x.status ? progHtml({ progress: x.progress, status: x.status }) : ""].filter(Boolean).join(" · "), sico("physical"))).join("")
        : line(badge(p.leased_by ? "leased" : "idle", p.leased_by ? "run" : ""), esc(p.name), "", p.leased_by ? `by ${esc(p.leased_by)}` : "", sico("physical")))).join("")}</section>` : "";
    $main.innerHTML = `${pageHead("Dashboard", { small: "every computer", info: "<p>What's in use on every computer of the lab: VMs running, building or waiting, containers, and tests. Click a line for its machine or its job; a computer's name opens its own dashboard, with its actions. Update all queues an update of every outdated machine and container on every computer.</p>", acts: updateAllBtn(true) })}
      <div class="labwrap">${got.map(section).join("")}${physHtml}</div>`;
  };
  await draw();
  state.refresh = draw;
  // Other computers' changes don't reach this page as events: again every 15 s.
  state.timers.push(setInterval(() => { if (!document.hidden && !routeLeft(me) && !menuOpen()) draw(); }, 15000));
}

// Machines › QEMU and Apple Virt: the machines of one engine, each a card with its disk tree.
// An engine that can't run here (engines.py) shows its panel first (hubUnavailable); machines
// defined anyway (a macOS one on a Linux computer) are listed under it.
// Apple Virt's slots: macOS VMs running of the most a Mac runs at once.
function slotsText(t, e) {
  const n = t.vms.filter((g) => engineOf(g) === "applevirt").reduce((s, g) => s + g.instances.filter((i) => i.running).length, 0);
  return `${n} of ${e?.slots || 2} running`;
}
export async function viewMachines(kind, t, e) {
  state.targets = t;
  const vms = t.vms.filter((g) => engineOf(g) === kind);
  const label = kind === "applevirt" ? "Apple Virt" : "QEMU";
  const usable = !e || (e.enabled && e.state === "ok");
  const add = usable ? btn("Add machine", { href: link("add") }) : "";
  const slots = kind === "applevirt" && usable ? `<span class="muted" style="font-size:13px" title="Apple's licence: two macOS VMs at once on a Mac; more wait their turn">macOS VMs: ${slotsText(t, e)}</span>` : "";
  const info = kind === "applevirt" ? "<p>macOS VMs, run by Apple's Virtualization framework on a Mac with Apple Silicon.</p>"
    : "<p>Linux and Windows VMs, run by QEMU (with KVM on Linux, Apple's Hypervisor framework on a Mac).</p>";
  $main.innerHTML = `${pageHead(label, { small: onNode(), info, side: engineSwitches(e), acts: `${slots}${usable ? memMeter(t) : ""}${vms.length ? add : ""}` })}
    ${hubUnavailable(e)}
    <div class="mcards">${vms.length ? stableOrder(`machines-${kind}`, vms, "guest").map(guestRows).join("")
      : usable ? `<div class="panel empty">No ${label} machines yet.<br>${btn("Add machine", { href: link("add") }, "primary")}</div>` : ""}
      ${leftoverMachinesCard((t.leftovers || []).filter((x) => x.engine === kind))}</div>`;
  wireFolds("wjtest.machineOpen", ".mcard");
  followBuilds();
  $main.querySelectorAll(".lrow.disk .what").forEach((w) => { if (!w.title) w.title = w.textContent.replace(/\s+/g, " ").trim(); });
}

// What a base build installed and what changed since the one before.
// An environment's layer: the versions it was asked for, each as written.
export function layerPins(tools) {
  if (!tools) return "";
  const pk = tools.packages || [];
  const all = [...(tools.toolsets || []), ...(Array.isArray(pk) ? pk : Object.values(pk).flat()),
    ...((tools.vcpkg?.packages) || [])].filter((x) => String(x).includes("="));
  const vc = tools.vcpkg ? (tools.vcpkg.manifest ? `vcpkg: a manifest, baseline ${esc(String(tools.vcpkg.manifest["builtin-baseline"] || "").slice(0, 10))}`
    : `vcpkg: baseline ${esc(String(tools.vcpkg.baseline).slice(0, 10))}`) : "";
  if (!all.length && !vc) return "";
  return `<tr><th>Versions asked for</th><td>${all.map((x) => `<code>${esc(x)}</code>`).join(" ")}${vc ? ` <span class="muted">${vc}</span>` : ""}</td></tr>`;
}
// The vcpkg libraries a tools layer's request asks for, by name (a manifest's dependencies).
export const vcpkgAsked = (tools) => (tools?.vcpkg?.manifest?.dependencies || tools?.vcpkg?.packages || [])
  .map((d) => (typeof d === "string" ? d : d?.name)).filter(Boolean).map(String);
// What a tools layer (an environment's) has: each toolset at the version it installed, the
// packages asked for, and its vcpkg libraries: those asked for and every one installed with them.
export function layerContents(rec) {
  const t = rec?.tools;
  if (!t) return "";
  const v = rec.toolset_versions || {};
  // Chips that wrap, as many to a line as fit: "name version", a note after it, muted.
  const table = (rows) => `<div class="pkcontents">${rows.map(([name, ver, note]) =>
    `<span class="pkchip">${name}${ver ? ` <span class="pkver">${ver}</span>` : ""}${note ? ` ${note}` : ""}</span>`).join("")}</div>`;
  // Each tool's version, when its build kept them (else the heading says so, once).
  const unknown = Object.keys(v).length ? '<span class="muted">not recorded</span>' : "";
  const ids = (t.toolsets || []).map((x) => String(x).split("=")[0]);
  const tools = [...(t.toolsets || []).map((x, i) => [esc(ids[i]), v[ids[i]] ? esc(v[ids[i]]) : String(x).includes("=") ? `<span class="muted">asked: ${esc(String(x).split("=").slice(1).join("="))}</span>` : unknown, ""]),
    ...Object.keys(v).filter((id) => !ids.includes(id)).map((id) => [esc(id), esc(v[id]), '<span class="muted">needed by the others</span>'])];
  const pk = Array.isArray(t.packages) ? t.packages : Object.values(t.packages || {}).flat();
  const part = (title, n, body, note = "") => `<div class="pkpart"><strong>${title}</strong> <span class="muted">(${n})${note ? ` · ${note}` : ""}</span>${body}</div>`;
  let out = tools.length ? part("Tools", tools.length, table(tools), Object.keys(v).length ? "" : "versions not recorded") : "";
  if (pk.length) out += part("Packages", pk.length, table(pk.map((x) => [esc(String(x)), ""])));
  if (t.vcpkg) {
    const deps = t.vcpkg.manifest?.dependencies || t.vcpkg.packages || [];
    const askedNames = new Set(vcpkgAsked(t));
    const base = t.vcpkg.manifest?.["builtin-baseline"] || t.vcpkg.baseline || "";
    const asked = deps.map((d) => (typeof d === "string" ? [esc(d), ""]
      : [esc(d.name), [d.platform ? `on ${esc(d.platform)}` : "", d.features?.length ? `features ${esc(d.features.map((f) => f.name || f).join(", "))}` : "",
        d["version>="] ? `version ≥ ${esc(d["version>="])}` : ""].filter(Boolean).map((x) => `<span class="muted">${x}</span>`).join(" ")]));
    const got = (rec.vcpkg_installed || []).map((line) => {
      const [name, ...ver] = line.split(" ");
      return [askedNames.has(name) ? `<strong>${esc(name)}</strong>` : esc(name), esc(ver.join(" ")), ""];
    });
    out += part("vcpkg libraries asked for", asked.length, table(asked), base ? `baseline <code>${esc(base.slice(0, 10))}</code>` : "");
    out += got.length ? part("vcpkg libraries installed", got.length, table(got), "in bold: those asked for; the others, what they need")
      : '<p class="muted asmall">Which vcpkg libraries it installed (with what they need) and their versions: not recorded. Rebuild it to see them.</p>';
  }
  return out;
}
export function packagesHtml(pk) {
  if (!pk) return "";
  const has = pk.added !== undefined;
  const n = has ? pk.added.length + pk.removed.length + pk.changed.length : 0;
  const part = (title, list, cls) => (list.length ? `<div class="pkpart"><strong>${title}</strong> <span class="muted">(${list.length})</span><pre class="log ${cls}">${esc(list.join("\n"))}</pre></div>` : "");
  return `<details><summary>Packages <span class="muted">(${pk.count}${has ? `; ${n ? `${n} changed` : "none changed"} since ${esc(pk.previous || "the build before")}` : ""})</span></summary>
    ${has ? part("Added", pk.added, "pkadd") + part("Removed", pk.removed, "pkdel") + part("Updated", pk.changed, "") : '<p class="muted">The first build with a package list: nothing to compare with yet.</p>'}
    <details><summary class="muted">All of them</summary><pre class="log">${esc(pk.list)}</pre></details></details>`;
}
