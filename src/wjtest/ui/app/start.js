// wjtest's web UI: Start: test something, there. (ui/app.js loads the modules.)
import { $main, API, authHeaders, link, state } from "./core.js";
import { api, esc, ORIGIN, toast, uploadTo } from "./helpers.js";
import { badge, btn, guardBtn, holdBtn, infoTip, pageHead, problemTip, stopBtn, whereLink } from "./screentools.js";
import { byRecent, kindTag, progHtml } from "./views.js";
import { menu } from "./hardware.js";
import { hubComputers, sico } from "./machines.js";
import { acardHtml, afld, dimCard } from "./addmachine.js";
import { listOf, shq } from "./dockerparts.js";
import { apkEvent, apkGo, apkLicences, apkLoad, apkPicked, apkWhereHtml } from "./startapk.js";
import { APK_RE, ARCHIVE_ACTIONS, ARCHIVE_RE, INSTALLER_RE, RUN_ARCHIVE, RUN_ARTIFACT_RE, CHECKABLE_RE, fileKind, openLabel, ilink, INSTALLER_OS, iw, iwhere, machinePage, openJobInfo, runFormData, START_ACTIONS, START_KINDS, START_LABEL, startDetect, startGitOf, startSide, startState } from "./startinput.js";
import { combineDialog, compName, envChecks, envFits, envLabel, envsOn, isCombined, makeBlueprints, pickKey, pickNameHtml, pickOf, pickSpec, pickWhy, pickWork, placeFamily, placeTarget, START_STEPS, startComputer, startData } from "./startwhere.js";
import { actLoad } from "./activity.js";
import { loadExamples } from "./examples.js";
import { containerLink, imageDetailBtn, imageLink, startImageBtn } from "./containers.js";
import { nodeDot } from "./settings.js";
import { apiBase } from "./running.js";
import { labSeen } from "./labactivity.js";
import { routeLeft, routeNow } from "./routing.js";
import { dialog, field } from "./workbench.js";
import { browseFiles, diffFrame, renderDiff, sizeTxt } from "./disks.js";
import { setCode } from "./highlight.js";
import { licenceBtns } from "./licences.js";
import { cliExtras, formFields, OSES, readSteps, recipeKeys, RUN_OPT_SECS, runOptionsHtml, runOptSums } from "./startopts.js";
import { isPrep, mergePlan, ownRow, planSystems, rowOf, rowParts, rowSystems, suggestMachines, SYSTEM_LABEL, systemOf, tryMakers, tryState } from "./startplan.js";

// ---- Start: test something, there ------------------------------------------------
// Numbered as Add machine is: 1 what to test, 2 what to do, 3 where (the machines available, each
// with its environments, or one to make), 4 its options; the footer starts it. Picks that need
// something made first (a machine, its build, an environment's layer) go to this computer's
// POST /start/staged, which makes them and then starts; the page shows how it goes.
//   #/start  #/start/on/<machine>  #/start/edit/<run>  #/start/recipe/<name>  #/start/again/<job>
//   #/start/path/<path> (Try it on a machine…)  #/start/example/<name> (one, in the form: run it,
//   or change it and save it as a custom recipe)  #/start/new (the form, empty)
//   #/start  #/start/recipes  #/start/examples  #/start/recent: the sidebar's tab (narrow: the
//   list, the page; wide: the empty form beside it)
// A repository's branches and tags (Start's ref list), by its URL: asked once while the UI is open.
const refsSeen = new Map();
export async function viewStart(mode, arg) {
  if (!runOptions) api("/run-options", { local: true }).then((x) => { runOptions = x.options; }, () => {});
  // Narrow, the form slides in over the list (body.actpicked) once it's drawn: the list stays
  // while it loads.
  const picked = !["", "recipes", "examples", "recent"].includes(mode);
  const tab = ["recipes", "examples", "recent"].includes(mode) ? mode : "";
  if (tab || mode === "new") mode = "";
  const sel = mode === "edit" ? `edit:${arg}` : mode === "again" ? `again:${arg}` : mode === "staged" ? `staged:${arg}` : mode === "recipe" ? `recipe:${arg}`
    : mode === "example" ? `example:${arg}` : picked ? "new" : "";
  const me = routeNow();
  envChecks.clear();
  // Every computer's machines and Docker targets (the form's places): asked now, beside the rest,
  // not after it (this one's for the form itself too).
  const here = Promise.all([api("/targets").catch(() => ({ vms: [] })), api("/containers").catch(() => ({ targets: [] }))]);
  const otherLab = Object.fromEntries(hubComputers().filter((w) => w !== state.where && labSeen.per[w] !== null).map((w) => [w,
    Promise.all([api("/targets", { where: w }).catch(() => null), api("/containers", { where: w }).catch(() => null)]).then(([t, c]) => ({ w, t, c }))]));
  const [recs, envl, combos, places, tools] = await Promise.all([api("/recipes", { where: "" }).catch(() => []), state.where ? [] : api("/envs", { local: true }).catch(() => []),
    state.where ? [] : api("/envs/combinations", { local: true, quiet: true }).catch(() => []),
    state.where ? [] : api("/env-places", { local: true, quiet: true }).catch(() => []),
    state.where ? [] : api("/toolsets", { local: true, quiet: true }).catch(() => []), startSide(sel, tab)]);
  const recipe = mode === "recipe" ? recs.find((x) => x.name === arg) : null;
  const manualRecipe = recipe?.action ? recipe : null;
  // An example: its recipe in the form, on its targets that have been tried (those this computer
  // has: below); not the user's to save over, so a new name saves it as a recipe.
  const example = mode === "example" ? (await loadExamples()).find((x) => x.name === arg) || null : null;
  const exTargets = example?.example?.targets || [];
  const data = await runFormData(mode === "again" || mode === "staged" || mode === "path" || manualRecipe ? "" : example ? "recipe" : mode, arg,
    example ? [{ ...example, editable: false, on: exTargets.filter((t) => t.tried).map((t) => t.on) }] : recs, here);
  if (routeLeft(me)) return;
  if (mode === "example") {
    const ex = example?.example || {};
    data.title = example ? `Example: ${ex.title || example.name}` : "Start";
    // Only where it comes from, beside the title: its own page says what it is.
    data.home = ex.home ? `<a class="sthome" href="${esc(ex.home)}" target="_blank" rel="noopener">${esc(ex.home.replace(/^https?:\/\//, ""))}</a>` : "";
    data.note = example ? "" : `No example ${esc(arg)}: pick one under Examples.`;
  }
  let input = data.from.git || data.from.source || "", ref = data.from.ref || "", action = mode === "edit" || mode === "recipe" || example ? "build" : "";
  let on = mode === "on" && arg ? [arg] : [...(data.from.on || [])], note = data.note, writable = false, show = "", rec = null;
  if (mode === "again") {
    const j = await api(`/jobs/${arg}`).catch(() => null);
    if (routeLeft(me)) return;
    const o = j ? openJobInfo(j) : null;
    if (o) {
      input = o.git || o.url || o.path || "";
      ref = o.gitref;
      action = o.action;
      writable = o.writable;
      on = o.ref ? [o.ref.startsWith("container:") ? `container:${o.ref.slice(10).replace(/^wjtest-/, "").replace(/-s[0-9a-f]{6}$/, "")}` : o.ref.split("/")[0]] : [];
      if (o.uploaded) note = "It was an uploaded file, which isn't kept: drop it again below.";
    }
  } else if (mode === "staged") {
    // A staged start (made ready first) that didn't start: its form again, its picks as they were.
    rec = await api(`/start/staged/${encodeURIComponent(arg)}`, { local: true }).catch(() => null);
    if (routeLeft(me)) return;
    const q = rec?.request || {};
    if (rec) {
      input = q.git || q.url || q.path || "";
      ref = q.ref || "";
      action = rec.mode === "run" ? "build" : q.action || "";
      writable = !!q.writable;
      if (rec.mode === "run") Object.assign(data.from, { git: q.git || "", ref: q.ref || "", command: q.command || "", packages: q.packages || "",
        artifacts: q.artifacts || "", setup: q.setup || "", env: q.env || "", after: q.after || "", timeout: q.timeout || "", keep: !!q.keep, keep_failed: !!q.keep_failed,
        setup_windows: q.setup_windows || "", command_windows: q.command_windows || "" });
      on = (q.on || []).filter((s) => String(s).startsWith("image:"));
      note = rec.state === "failed" ? `It didn't start: <span class="bad">${stagedErrHtml(rec.error)}</span>` : "It's still being made ready.";
      if (q.upload) note += " It was an uploaded file, which isn't kept: drop it again below.";
    } else note = "That start isn't known any more.";
  } else if (mode === "path") {
    input = arg;
    note = APK_RE.test(arg) ? "From a run's artifacts: try it on an Android device." : "From a run's artifacts: try it on a machine.";
    // An installer, or an archive of a run's: installed (or unpacked) and started, then its screen.
    if (INSTALLER_RE.test(arg) || (ARCHIVE_RE.test(arg) && RUN_ARTIFACT_RE.test(arg))) action = "run";
  } else if (manualRecipe) {
    input = manualRecipe.git || manualRecipe.url || manualRecipe.path || "";
    ref = manualRecipe.ref || "";
    action = manualRecipe.action;
    on = [manualRecipe.on || []].flat();
    writable = !!manualRecipe.writable;
    show = manualRecipe.show || "";
    note = `${esc(manualRecipe.description || "")} <span class="muted">(${esc(manualRecipe.from || "")})</span>`;
  }
  Object.assign(startState, { kind: startDetect(input), kindSet: false, action, upload: null, file: null, tab: "have", busy: null, apk: null,
    opts: { ...data.from, ...formFields(data.from), writable, show }, extraEnv: {}, make: null, specText: "", osTab: {}, files: {} });
  // A pack's files (its folder's: Options › Files), and those added here before it's saved.
  const packFiles = () => [...new Set([...(data.from.files || []), ...Object.keys(startState.files)])].sort();
  if (input && data.from.source && !data.from.git) Object.assign(startState, { kind: "folder", kindSet: true });
  // The lab: each computer's machines and Docker targets (one that doesn't answer is left out).
  const lab = await Promise.all(hubComputers().filter((w) => labSeen.per[w] !== null).map((w) => (w === state.where
    ? Promise.resolve({ w, t: data.t, c: data.c }) : otherLab[w])));
  if (routeLeft(me)) return;
  startData.lab = lab.filter((x) => x.t).map((x) => ({ ...x, vms: (x.t.vms || []).filter((v) => !v.physical && !v.plain), conts: x.c?.targets || [] }));
  startData.envs = envl || [];
  startData.combos = combos || [];
  startData.places = places || [];
  startData.tools = tools || [];
  // An example's targets: those this computer has (its machine, its Docker target).
  if (example) on = on.filter((s) => { const p = pickOf(s, startData.lab), L = p && startData.lab.find((x) => x.w === p.where);
    return !!L && (p.kind === "docker" ? L.conts.some((c) => c.target === p.machine) : L.vms.some((v) => v.guest === p.machine)); });
  startState.picks = on.map((s) => pickOf(s, startData.lab)).filter(Boolean);
  // An example: nothing picked; the machines it was tried on first among the suggestions, one
  // to pick (testing an example on every system is rarely what's wanted).
  startState.seenPicks = [];
  startState.firstPicks = example ? startState.picks.splice(0) : [];
  // A staged start's picks: a machine it made is now the user's; one to make, made again.
  if (rec) startState.picks.push(...rec.picks.map((p) => ({ where: p.where, kind: p.kind, machine: p.made || p.machine, env: p.env,
    ...(p.make && !p.made ? { make: p.make } : {}) })));
  const images = on.filter((s) => String(s).startsWith("image:")).map((s) => s.slice(6));
  startState.opts.images = images.join(", ");
  // The plan: rows of steps, the ticked ones the run. A recipe, an example or
  // a run to edit: itself, one row, ticked, its machines as they were; a sequence recipe: shown
  // as it is (Review), run by its name.
  startState.seq = recipe?.sequence?.length ? recipe : null;
  startState.plan = { rows: [], looked: false, busy: false, said: "", applied: {}, left: [], picksTouched: on.length > 0 || !!example, own: 0 };
  if (!startState.seq && (data.from.steps?.length || data.from.command || Object.values(data.from.on_os || {}).some((t) => t?.command))) {
    const name = example ? (example.example?.title || example.name) : recipe ? recipe.name : mode === "edit" ? "the run" : "this run";
    const row = rowOf({ id: "recipe", title: name, from: example ? "wjtest's example" : recipe ? `recipe ${recipe.name}` : "the form", recipe: data.from, systems: null });
    startState.plan.rows = [{ ...row, on: [], ticked: true }];
  }
  const title = example ? data.title : recipe ? `Recipe: ${recipe.name}` : mode === "edit" ? data.title : mode === "on" ? `Start on ${arg}` : mode === "again" || mode === "staged" ? "Start again" : "Start";
  const back = `<a class="stback" href="${link(tab ? `start/${tab}` : "start")}" title="Back to the list" aria-label="Back to the list">←</a>`;
  const acts = [recipe?.editable ? menu([guardBtn("Delete recipe", { recipedel: recipe.name, confirm: `Delete the recipe ${recipe.name}?` })]) : "",
    mode ? btn("Start over", { href: whereLink("", "start/new") }) : ""].join("");
  $main.innerHTML = `${pageHead(`${back}${esc(title)}`, { small: data.home || "", acts,
      info: "Test something on the available machines: a git repository (build and test it, or open it in a terminal), a web page, an installer, a file or a folder of this computer, in fresh VMs or containers, optionally with an environment's tools. A machine that doesn't exist yet can be made on the way." })}
    <div class="addpage startpage">
      ${note ? `<p class="muted startnote">${note}</p>` : ""}
      <div class="sttabrow"><nav class="ptabs sttabs" role="tablist" aria-label="Steps" id="st-tabs"></nav>
        <div class="stbar" id="st-bar"></div></div>
      <div class="stmsgline"><span class="stchips" id="st-chips"></span><span class="muted st-msg"></span><span class="stnav" id="st-nav"></span></div>
      <div class="stpane" data-stpane="source">
      ${acardHtml(1, "What to test", "", `<div class="startbox" id="st-box">
        <div class="startinrow"><input id="st-in" value="${esc(input)}" autocomplete="off" spellcheck="false" aria-label="What to test"
            placeholder="https://github.com/org/project, a web page, an installer's link, or ~/a/folder">
          <select id="st-kind" title="What it is: detected from the input; change it if the detection is wrong">
            <option value="">—</option>${START_KINDS.map(([k, l]) => `<option value="${k}">${l}</option>`).join("")}</select></div>
        <div class="startdrop muted" id="st-drop">or drop a file here · <label class="linkish">Browse…<input type="file" id="st-file" hidden></label>
          <span id="st-up"></span></div>
        <div class="startref" id="st-refrow">${field("Branch, tag or commit", `<div class="strefin"><input id="st-ref" value="${esc(ref)}" placeholder="the default branch" autocomplete="off">
          <div class="menu left strefs"><button type="button" class="menubtn" data-menu="1" data-strefs="1" title="The repository's branches and tags (asks it now)" aria-label="Branches and tags">▾</button>
            <div class="menuitems" id="st-refs"></div></div></div>`)}</div>
        <p class="muted asmall" id="st-unknown" hidden>Not recognised: a link (https://…, git@host:path) or a path on this computer (/…, ~/…). Pick what it is above if it guessed wrong.</p></div>`)}
        <div id="st-act"></div></div>
      <div class="stpane" data-stpane="plan" hidden><div id="st-plan"></div></div>
      <div class="stpane" data-stpane="where" hidden><div id="st-where"></div></div>
      <div class="stpane" data-stpane="review" hidden><div id="st-seq"></div><div id="st-opts"></div></div>
      <div id="st-foot"></div>
    </div>`;
  // The steps (tabs): Source; for Build and test its Plan; Machines; Review.
  // One shown at a time; a new start or an example at Source, a recipe or a run to edit at Review.
  const stepsShown = () => (startState.seq ? ["source", "review"] : startState.kind === "apk" ? ["source", "where"]
    : startState.action === "build" ? ["source", "plan", "where", "review"] : ["source", "where", "review"]);
  // An Android app's step 2 is its device (startapk.js), not machines.
  const stepLabel = (k) => (k === "where" && startState.kind === "apk" ? "Device" : STEP_LABEL[k]);
  const apkRedraw = () => { if (startState.kind === "apk" && !startState.busy) { drawWhere(); drawFoot(); } };
  const stepNum = (k) => Math.max(1, stepsShown().indexOf(k) + 1);
  const drawTabs = () => {
    document.getElementById("st-tabs").innerHTML = stepsShown().map((k, i) => `<button type="button" role="tab" data-sttab="${k}" class="${k === startState.step ? "on" : ""}" aria-selected="${k === startState.step}">
      <span class="anum">${i + 1}</span><span>${stepLabel(k)}</span></button>`).join("");
  };
  const showStep = (k) => {
    if (!stepsShown().includes(k)) k = "source";
    startState.step = k;
    drawTabs();
    document.querySelectorAll(".startpage [data-stpane]").forEach((el) => {
      el.hidden = el.dataset.stpane !== k;
      // An editor drawn while its tab was hidden has no size yet.
      if (!el.hidden) el.querySelectorAll(".CodeMirror").forEach((cm) => cm.CodeMirror?.refresh());
    });
    if (k === "where") { pickForPlan(); drawWhere(); fitList(); drawFoot(); }
    if (k === "review") { drawSummary(); fitOpts(); }
    if (k === "plan") {
      drawPlan();
      // Looked at on arriving, once (Look again: again).
      if (!startState.plan.looked && !startState.plan.busy && !startState.plan.rows.length && inEl.value.trim()) lookAtProject();
    }
    drawFoot();
  };
  // A run's artifact (its run page's Try it › another machine): the machine to pick next.
  startState.step = ["recipe", "edit"].includes(mode) && input ? "review" : mode === "path" && (action === "run" || APK_RE.test(arg)) ? "where" : "source";
  const inEl = document.getElementById("st-in"), kindEl = document.getElementById("st-kind"), refEl = document.getElementById("st-ref");
  const upEl = document.getElementById("st-up");
  let optsFor = null;           // which options card is drawn: build | manual:<action> | ""
  const draw = () => {
    const kind = startState.kind;
    kindEl.value = kind;
    document.getElementById("st-refrow").hidden = kind !== "git";
    document.getElementById("st-unknown").hidden = !!kind || !inEl.value.trim();
    // An archive: its copy and open unpack it first (launch.py), and say so.
    const fname = startState.file?.name || inEl.value.trim();
    const acts = (kind === "file" && ARCHIVE_RE.test(fname) ? [...(RUN_ARTIFACT_RE.test(inEl.value) ? [RUN_ARCHIVE] : []), ...ARCHIVE_ACTIONS] : START_ACTIONS[kind] || [])
      .filter(([a]) => !(startState.upload && a === "build"));
    if (!acts.some(([a]) => a === startState.action)) startState.action = (acts[0] || [""])[0];
    const cur = acts.find(([a]) => a === startState.action);
    const hintOf = (hint) => hint.replace(/^(manual|automatic)(, from a terminal)?: /, "");
    document.getElementById("st-act").innerHTML = kind ? `<section class="acard stdo"><span class="stdolabel">What to do</span>
        <div class="stdobtns" role="radiogroup" aria-label="What to do">${acts.map(([a, label, hint]) => `<button type="button" role="radio" class="stdobtn${a === startState.action ? " on" : ""}"
          data-stact="${a}" aria-checked="${a === startState.action}" title="${esc(hintOf(hint))}">${sico(START_SICO[a] || "build")}${esc(label)}</button>`).join("")}</div>
        ${cur ? `<p class="muted stdohint">${esc(hintOf(cur[2]))} <span class="stdokind">${/^automatic/.test(cur[2]) ? "automatic" : "manual"}</span></p>` : ""}</section>`
      : '<section class="acard stdo adim"><span class="stdolabel">What to do</span><span class="muted">What it is decides: enter it in 1 first</span></section>';
    drawTabs();
    drawPlan();
    drawWhere();
    const want = !startState.action ? "" : startState.action === "build" ? "build" : `manual:${startState.action}`;
    if (want !== optsFor) { keepOpts(); optsFor = want; drawOpts(); }
    drawSummary();
    drawFoot();
  };
  // Where (2, with what to do): the picks, then the machines there are or one to make.
  const drawWhere = () => {
    const el = document.getElementById("st-where");
    if (startState.kind === "apk") {
      el.innerHTML = apkWhereHtml(stepNum("where"));
      apkLoad((w) => startData.lab.find((x) => x.w === w)?.vms || null, () => { if (!routeLeft(me)) apkRedraw(); });
      return;
    }
    if (!startState.action) { el.innerHTML = dimCard(stepNum("where"), "Machines", "The machines it runs on"); return; }
    const picked = startState.picks.map((p, i) => {
      const why = pickWhy(p, startData.lab.find((x) => x.w === p.where)?.vms.find((v) => v.guest === p.machine));
      const work = pickWork(p);
      return `<span class="stpick${why ? " bad" : ""}" title="${esc([p.env ? envLabel(p.env) : "", why || work || "ready"].filter(Boolean).join(": "))}">${p.where ? nodeDot(p.where) : ""}${pickTag(p)}
        ${p.make ? '<span class="stnew">new</span>' : ""}<span class="stpname">${pickNameHtml(p)}</span>
        ${p.where ? `<span class="muted">on ${esc(p.where)}</span>` : ""}${why ? problemTip(why) : ""}
        <button type="button" class="stx" data-unpick="${i}" aria-label="remove">×</button></span>`;
    }).join("");
    const counts = whereCounts();
    if (!["vm", "docker", "make"].includes(startState.tab)) {
      startState.tab = startState.picks.some((p) => p.kind === "vm") || !startState.picks.length && counts.vm ? "vm" : counts.docker ? "docker" : counts.vm ? "vm" : "make";
    }
    const tab = startState.tab;
    const npick = (k) => startState.picks.filter((p) => p.kind === k).length;
    const ltab = (v, label, n, picked) => `<label><input type="radio" name="st-tab" value="${v}"${tab === v ? " checked" : ""}>${label}${n != null ? ` <span class="stcount">${n}</span>` : ""}${picked ? ` <span class="stpickn" title="${picked} picked">${picked}</span>` : ""}</label>`;
    const keep = el.querySelector(".stlist")?.scrollTop || 0;
    startState.otherOpen ??= false;
    const full = acardHtml("", "All machines", "", `
      <div class="stpicked">${picked || '<span class="muted">Nothing picked yet: pick below, or type its name.</span>'}</div>
      <div class="stlisthead"><div class="seg stlisttabs">${ltab("vm", "VMs", counts.vm, npick("vm"))}${ltab("docker", "Docker", counts.docker, npick("docker"))}${ltab("make", "Make one", null, startState.picks.filter((p) => p.make).length)}</div>
        <div class="stspec"><input id="st-spec" class="text mono" list="st-specs" value="${esc(startState.specText || "")}" autocomplete="off" spellcheck="false"
            placeholder="or a name: env@vm:windows-11" aria-label="A machine by name" title="A machine by its name, with environments: installer-windows@msvc-cmake@vm:windows-11, docker:c-cmake@debian-13-xfce">
          <datalist id="st-specs">${specSuggestions().map((x) => `<option value="${esc(x)}">`).join("")}</datalist>
          <button type="button" data-stspec="1">Add</button></div></div>
      <div class="bad asmall" id="st-specwhy"></div>
      ${tab === "make" ? `<div class="sttab">${makeHtml()}</div>` : `<div class="stlist">${haveHtml(tab)}</div>`}`,
      '<button type="button" class="linkish" data-stother="1">Close</button>');
    el.innerHTML = suggestHtml() + (startState.otherOpen ? full : "");
    if (TB().open) drawTb();
    if (tab === "make") makeSync();
    const list = el.querySelector(".stlist");
    if (list) list.scrollTop = keep;
    fitList();
  };
  // Machines for a plan: a group per system its steps run on, wjtest's pick
  // ticked; the rest of the lab behind Other machines….
  // The tag builder (Machines, for a plan): an empty tag to type a machine's name in, or to build
  // one with the menu under it, a step at a time: the computer, the machine, its environments.
  // Back (or Backspace in the empty field) undoes the last choice.
  const TB = () => (startState.tb ||= { open: false, w: null, kind: "", machine: "", envs: [], text: "", hi: 0, why: "" });
  const tbReset = () => Object.assign(TB(), { open: false, w: null, kind: "", machine: "", envs: [], text: "", hi: 0, why: "" });
  const tbMulti = () => startData.lab.length > 1;
  const tbStep = () => { const T = TB(); return !T.open ? "" : T.w == null ? "node" : !T.machine ? "machine" : "env"; };
  const tbRow = () => {
    const T = TB(), L = startData.lab.find((x) => x.w === T.w);
    return T.kind === "vm" ? L?.vms.find((v) => v.guest === T.machine) : L?.conts.find((c) => c.target === T.machine);
  };
  let tbOpts = [];
  const tbOptions = () => {
    const T = TB(), step = tbStep(), lab = startData.lab;
    if (step === "node") return lab.map((L) => ({ label: compName(L.w), sub: L.w ? "" : "this computer", dot: L.w, act: "node", v: L.w }));
    if (step === "machine") {
      const L = lab.find((x) => x.w === T.w) || { vms: [], conts: [] }, need = planSystems(startState.plan.rows, lab);
      const os = [];
      for (const v of L.vms) {
        const p = { where: T.w, kind: "vm", machine: v.guest, env: "" };
        os.push({ label: v.guest, sub: [v.desc || v.os, v.image ? "" : "built first"].filter(Boolean).join(" · "), dis: pickWhy(p, v), act: "machine", v: p, rank: need[systemOf(p, lab)] === "needed" ? 0 : 1 });
      }
      for (const c of L.conts.filter((x) => x.built)) {
        const p = { where: T.w, kind: "docker", machine: c.target, env: "" };
        os.push({ label: c.target, sub: `Docker${c.desc ? ` · ${c.desc}` : ""}`, dis: pickWhy(p), act: "machine", v: p, docker: true, rank: need[systemOf(p, lab)] === "needed" ? 0 : 1 });
      }
      return [...os.sort((a, b) => a.rank - b.rank), { label: "New machine…", sub: "one to make, from a blueprint", act: "make" }];
    }
    if (step === "env") {
      if (state.where || (T.kind === "docker" && T.w)) return [];
      const row = tbRow() || (T.kind === "vm" ? { guest: T.machine } : { target: T.machine });
      const placed = envsOn(T.w, T.kind, row), fam = placeFamily(placeTarget(T.w, T.kind, T.machine));
      const left = (startData.envs || []).filter((e) => !e.problem && envFits(e, fam) && !placed.some((x) => x.name === e.name));
      return [...placed.map((e) => ({ label: e.name, sub: e.state === "built" ? "built here" : "built first", act: "env", v: e.name })),
        ...left.map((e) => ({ label: e.name, sub: "built first", act: "env", v: e.name }))].filter((o) => o.act !== "env" || !T.envs.includes(o.v));
    }
    return [];
  };
  const tbTagHtml = () => {
    const T = TB(), step = tbStep();
    const envs = T.envs.map((e) => `<span class="lv">${esc(e)}</span><span class="sep">@</span>`).join("");
    const place = T.w == null ? "" : `${T.w ? `${nodeDot(T.w)}<span class="tbnode">${esc(T.w)}/</span>` : ""}${T.machine ? `${pickTag(T)}<strong>${esc(T.machine)}</strong>` : ""}`;
    const hint = { node: "computer", machine: "machine", env: "environment" }[step] || "";
    const input = `<input class="tbin" id="st-tbin" value="${esc(T.text)}" size="${Math.max(T.open ? 10 : 14, T.text.length + 1)}" autocomplete="off" spellcheck="false"
      placeholder="${T.open ? `${hint}…` : "+ Add a machine"}" aria-label="A machine: type its name, or build it from the menu">`;
    return `<span class="tbtag stpick${T.open ? " open" : ""}${T.why ? " bad" : ""}" data-tbopen="1">${step === "env" ? input + envs + place : envs + place + input}</span>`;
  };
  const tbMenuHtml = () => {
    const T = TB(), step = tbStep();
    if (!step) return "";
    const q = T.text.trim().toLowerCase();
    tbOpts = tbOptions().filter((o) => !q || o.label.toLowerCase().includes(q));
    // The environments' list has nothing highlighted until the user moves in it: Enter adds the tag.
    if (T.hi >= tbOpts.length) T.hi = step === "env" ? -1 : Math.max(0, tbOpts.length - 1);
    if (step !== "env" && T.hi < 0) T.hi = 0;
    const back = (step === "machine" && tbMulti()) || step === "env";
    const envNo = step === "env" && (state.where || (T.kind === "docker" && T.w));
    return `<div class="tbmenu" role="listbox">
      <div class="tbhead">${back ? '<button type="button" data-tbback="1" title="Undo the last choice (Backspace)">← Back</button>' : ""}
        <span class="spacer"></span><button type="button" data-tbcancel="1" title="Escape">Cancel</button>
        ${step === "env" ? '<button type="button" class="primary" data-tbadd="1" title="Enter">Add</button>' : ""}</div>
      ${tbOpts.map((o, k) => `<button type="button" class="tbopt${k === T.hi ? " hi" : ""}${o.dis ? " dis" : ""}${o.act === "done" || o.act === "make" ? " tbact" : ""}" data-tbopt="${k}"${o.dis ? ` title="${esc(o.dis)}"` : ""}>
        <span class="tblabel">${o.dot != null && o.dot !== undefined && o.act === "node" ? nodeDot(o.dot) : ""}${o.docker ? kindTag("container", "docker") : ""}${esc(o.label)}</span>
        <span class="muted tbsub">${esc(o.dis || o.sub || "")}</span></button>`).join("")
        || (step === "env" && !q ? "" : `<div class="muted tbnone">${q && /[@:/]/.test(q) ? "Enter adds it as written" : "Nothing matches"}</div>`)}
      ${T.why ? `<div class="bad tbwhy">${esc(T.why)}</div>` : ""}
      ${envNo ? '<div class="muted tbnone">Environments go on this computer\'s Docker, and on VMs from this computer\'s Start.</div>' : ""}</div>`;
  };
  const drawTb = (focus = TB().open) => {
    const el = document.getElementById("st-tb");
    if (!el) return;
    el.innerHTML = tbTagHtml() + tbMenuHtml();
    if (focus) { const i = document.getElementById("st-tbin"); i?.focus(); i?.setSelectionRange(i.value.length, i.value.length); }
  };
  const tbMenuOnly = () => {
    const el = document.getElementById("st-tb"), m = el?.querySelector(".tbmenu");
    if (m) m.outerHTML = tbMenuHtml(); else if (el) el.insertAdjacentHTML("beforeend", tbMenuHtml());
  };
  const tbOpen = () => { const T = TB(); if (T.open) return; T.open = true; if (!tbMulti()) T.w = startData.lab[0]?.w ?? ""; drawTb(); };
  const tbCommit = () => {
    const T = TB(), p = { where: T.w, kind: T.kind, machine: T.machine, env: T.envs.join("@") };
    if (p.env) (startState.extraEnv[`${p.kind}:${p.where}/${p.machine}`] ||= []).push(p.env);
    if (!startState.picks.some((x) => pickKey(x) === pickKey(p))) startState.picks.push(p);
    startState.plan.picksTouched = true;
    tbReset(); drawWhere(); drawFoot();
  };
  const tbChoose = (o) => {
    const T = TB();
    if (!o || o.dis) return;
    Object.assign(T, { text: "", hi: 0, why: "" });
    if (o.act === "node") T.w = o.v;
    else if (o.act === "machine") Object.assign(T, { kind: o.v.kind, machine: o.v.machine });
    else if (o.act === "env") { T.envs.unshift(o.v); T.hi = -1; }
    else if (o.act === "done") { tbCommit(); return; }
    else if (o.act === "make") { tbReset(); Object.assign(startState, { tab: "make", otherOpen: true }); drawWhere(); fitList(); document.querySelector("#st-where .acard:last-child")?.scrollIntoView({ behavior: "smooth", block: "start" }); return; }
    drawTb();
  };
  const tbBack = () => {
    const T = TB(), step = tbStep();
    Object.assign(T, { text: "", hi: 0, why: "" });
    if (step === "env" && T.envs.length) T.envs.shift();
    else if (step === "env") Object.assign(T, { kind: "", machine: "" });
    else if (step === "machine" && tbMulti()) T.w = null;
    else { tbReset(); drawTb(false); return; }
    drawTb();
  };
  // Typed out whole (env@vm:node/machine): added as written, or why not.
  const tbTyped = () => {
    const T = TB(), why = pickBySpec(T.text.trim());
    if (why) { T.why = why; tbMenuOnly(); return; }
    startState.plan.picksTouched = true;
    tbReset(); drawWhere(); drawFoot();
  };
  const suggestHtml = () => {
    // The made machines the plan suggests, and whatever else is picked: a chip each, a click picks or drops it.
    const picked = new Set(startState.picks.map(pickKey));
    const all = [];
    const add = (p) => { if (!all.some((x) => pickKey(x) === pickKey(p))) all.push(p); };
    (startState.firstPicks || []).forEach(add);
    // A plan's machines (Build and test); for the other actions, what's picked.
    if (startState.action === "build") for (const g of suggestMachines(startState.plan.rows, startData.lab)) g.items.filter((x) => x.ready).slice(0, 6).forEach((x) => add(x.p));
    // What's been picked stays as a chip when dropped, to pick again.
    const seen = (startState.seenPicks ||= []);
    startState.picks.forEach((p) => { if (!seen.some((x) => pickKey(x) === pickKey(p))) seen.push(p); });
    seen.forEach(add);
    const whyOf = (p) => pickWhy(p, startData.lab.find((x) => x.w === p.where)?.vms.find((v) => v.guest === p.machine));
    // VMs first, then Docker targets: a line each.
    const chipsOf = (list) => list.map((p) => `<button type="button" class="stpick sgchip${picked.has(pickKey(p)) ? " on" : ""}${whyOf(p) ? " bad" : ""}" data-sgpick="${esc(JSON.stringify(p))}" aria-pressed="${picked.has(pickKey(p))}"${whyOf(p) ? ` title="${esc(whyOf(p))}"` : ""}>
        <span class="tick"></span>${p.where ? nodeDot(p.where) : ""}${pickTag(p)}<span class="stpname">${pickNameHtml(p)}</span>${p.where ? `<span class="muted">on ${esc(p.where)}</span>` : ""}</button>`).join("");
    const chips = [all.filter((p) => p.kind !== "docker"), all.filter((p) => p.kind === "docker")].filter((l) => l.length)
      .map((l) => `<div class="sgchips">${chipsOf(l)}</div>`).join("");
    const act = startState.action;
    return acardHtml(stepNum("where"), act === "build" ? "Suggested machines" : "Machines", act === "build" ? ""
      : act === "check" ? "A fresh VM on each, released when its check ends" : "A fresh VM or container on each: held until released, or until idle", `
      ${chips ? `<div class="sggroups">${chips}</div>` : ""}
      <div class="mfoot"><span class="tb" id="st-tb">${tbTagHtml()}${tbMenuHtml()}</span>
</div>`);
  };
  // The machine list: on a wide window with room, a box of its own down to the window's bottom
  // (measured from the page's top, wherever it's scrolled to: what's above it changes); on a
  // narrow one, or without the room, all of it in the page, which scrolls (the tabs and Run stay
  // at the top): a short box inside a long page is hard to scroll.
  const fitList = () => {
    const l = document.querySelector("#st-where .stlist");
    if (!l || !l.offsetParent) return;
    const top = l.getBoundingClientRect().top + window.scrollY;
    const room = Math.floor(window.innerHeight - top - 34);
    const flow = window.innerWidth < 900 || room < 260;
    l.classList.toggle("flow", flow);
    l.style.maxHeight = flow ? "" : `${room}px`;
  };
  // Options (Build and test): the card as tall as the window has room for, its sections scrolled
  // in it; little room, or narrow (the list a row above), the card as tall as its tallest section.
  const fitOpts = () => {
    const g = document.querySelector("#st-opts .stoptgrid");
    if (!g || !g.offsetParent) return;
    const top = g.getBoundingClientRect().top + window.scrollY;
    const room = Math.floor(window.innerHeight - top - 48);   // the card's border, the gap, main's padding
    const fit = window.innerWidth > 760 && room >= 420;
    g.classList.toggle("fit", fit);
    g.style.height = fit ? `${room}px` : "";
  };
  const onResize = () => { fitList(); fitOpts(); };
  window.addEventListener("resize", onResize);
  state.cleanup.push(() => window.removeEventListener("resize", onResize));
  // How many each list has: VMs (every computer's), Docker (those a start here can use).
  const whereCounts = () => ({
    vm: startData.lab.reduce((n, { vms }) => n + vms.length, 0),
    docker: startData.lab.reduce((n, { w, conts }) => n + (startState.action === "build" && w ? 0 : conts.filter((x) => x.built).length), 0) });
  // The names the box offers: each machine, and each environment on it (as its chips have them).
  const specSuggestions = () => startData.lab.flatMap(({ w, vms, conts }) => [
    ...vms.flatMap((v) => [placeTarget(w, "vm", v.guest), ...envsOn(w, "vm", v).map((e) => `${e.name}@${placeTarget(w, "vm", v.guest)}`)]),
    ...(w ? [] : conts.filter((x) => x.built).flatMap((x) => [`docker:${x.target}`, ...envsOn("", "docker", x).map((e) => `docker:${e.name}@${x.target}`)]))]);
  // A pick by its name (the box): env@…@vm:machine, docker:env@target, a machine, node/machine.
  // Added as a pick: "" when it was, else why not (the box, a named build's machines).
  const pickBySpec = (text) => {
    const p = pickOf(text, startData.lab);
    if (!p) return "not a machine's name (a VM of a machine, image: and host can't be picked here)";
    const L = startData.lab.find((x) => x.w === p.where);
    const there = p.kind === "vm" ? L?.vms.some((v) => v.guest === p.machine) : L?.conts.some((x) => x.target === p.machine);
    if (!there) return `no ${p.kind === "vm" ? "machine" : "Docker target"} ${p.machine}${p.where ? ` on ${p.where}` : ""}`;
    const known = new Set([...(startData.envs || []), ...(startData.tools || [])].map((e) => e.name || e.id));
    const missing = p.env ? p.env.split(/[+@]/).map((n) => n.replace(/^tool:/, "").split("=")[0]).filter((n) => !known.has(n)) : [];
    if (missing.length) return `no environment or tool ${missing.join(", ")} on this computer`;
    if (p.env && (state.where || (p.kind === "docker" && p.where))) return "environments go on this computer's Docker, and on any computer's VMs from this computer's Start";
    if (p.env) (startState.extraEnv[`${p.kind}:${p.where}/${p.machine}`] ||= []).push(p.env);
    if (!startState.picks.some((x) => pickKey(x) === pickKey(p))) startState.picks.push(p);
    return "";
  };
  const addSpec = () => {
    const box = document.getElementById("st-spec"), why = document.getElementById("st-specwhy");
    const text = box.value.trim();
    if (!text) return;
    const no = pickBySpec(text);
    if (no) { why.textContent = no; box.focus(); return; }
    startState.specText = "";
    drawWhere(); drawFoot();
  };
  // The user's machines: each computer's, a row each, its environments as chips beside it.
  const haveHtml = (only) => {
    const build = startState.action === "build";
    const lab = startData.lab.length > 1;
    const keys = new Set(startState.picks.map(pickKey));
    const chip = (p, label, cls, hint, why) => {
      const k = pickKey(p);
      return `<label class="chip ${cls}${why ? " off" : ""}" title="${esc(why || hint)}"><input type="checkbox" data-pick="${esc(JSON.stringify(p))}"${keys.has(k) ? " checked" : ""}${why ? " disabled" : ""}>
        <span class="tick"></span>${label}</label>`;
    };
    const envChips = (w, kind, row, name) => {
      const placed = envsOn(w, kind, row);
      const extra = (startState.extraEnv[`${kind}:${w}/${name}`] || []).filter((e) => !placed.some((x) => x.name === e)).map((e) => ({ name: e, state: "none" }));
      const picked = startState.picks.filter((p) => p.where === w && p.kind === kind && p.machine === name && p.env && !placed.some((x) => x.name === p.env)
        && !extra.some((x) => x.name === p.env)).map((p) => ({ name: p.env, state: "none" }));
      return [...placed, ...extra, ...picked];
    };
    const addEnv = (w, kind, name, have) => {
      if (state.where || (kind === "docker" && w)) return "";
      const fam = placeFamily(placeTarget(w, kind, name));      // only those whose tools can go there
      const left = (startData.envs || []).filter((e) => !e.problem && !have.some((x) => x.name === e.name) && envFits(e, fam));
      return `<select class="stenvadd" data-envfor="${esc(`${kind}:${w}/${name}`)}" title="Its tools: one of this computer's environments, or several combined, built on it first if they haven't been">
        <option value="">+ environment</option>${left.map((e) => `<option value="${esc(e.name)}">${esc(e.name)}</option>`).join("")}
        <option value="+combine">Combine…</option></select>`;
    };
    const vmRow = (w, v) => {
      const p = { where: w, kind: "vm", machine: v.guest, env: "" };
      const why = pickWhy(p, v);
      const envs = envChips(w, "vm", v, v.guest);
      const meta = [v.desc || v.os, v.arch, v.image ? "" : "not built yet", v.made_by === "start" ? "made by Start" : ""].filter(Boolean).join(" · ");
      return `<div class="strow${why ? " off" : ""}"><div class="stname"><span class="sttitle"><strong>${esc(v.guest)}</strong>${why ? problemTip(why) : ""}</span><small class="muted">${esc(meta)}</small></div>
        <div class="chips">${chip(p, "as it is", "", v.image ? "a fresh VM on its setup" : "built first", why)}
          ${envs.map((e) => chip({ ...p, env: e.name }, `${esc(e.name)}${e.state === "built" ? "" : ' <small>to build</small>'}`, "envchip",
            `${isCombined(e.name) ? `${e.name}: ` : ""}${e.state === "built" ? `${envLabel(e.name)}'s tools, built` : `${envLabel(e.name)}'s tools: built first (once; kept for next time)`}`, why)).join("")}
          ${why ? "" : addEnv(w, "vm", v.guest, envs)}</div></div>`;
    };
    const dockRow = (w, x) => {
      const p = { where: w, kind: "docker", machine: x.target, env: "" };
      const why = pickWhy(p);
      const envs = envChips(w, "docker", x, x.target);
      return `<div class="strow${why ? " off" : ""}"><div class="stname" title="${esc(x.desc || "")}"><span class="sttitle"><strong>${esc(x.target)}</strong>${why ? problemTip(why) : ""}</span><small class="muted">${esc(x.desc || "Docker")}</small></div>
        <div class="chips">${chip(p, "as it is", "", "a container of its image", why)}
          ${envs.map((e) => chip({ ...p, env: e.name }, `${esc(e.name)}${e.state === "built" ? "" : ' <small>to build</small>'}`, "envchip",
            `${isCombined(e.name) ? `${e.name}: ` : ""}${e.state === "built" ? `${envLabel(e.name)}'s tools, built` : `${envLabel(e.name)}'s tools: built first`}`, why)).join("")}
          ${why ? "" : addEnv(w, "docker", x.target, envs)}</div></div>`;
    };
    const sections = startData.lab.map(({ w, vms, conts }) => {
      const vs = only === "docker" ? [] : [...vms].sort(byRecent("guest")), ds = only === "vm" ? [] : conts.filter((x) => x.built).sort(byRecent("target"));
      if (!vs.length && !ds.length) return "";
      // A run from here can't use another computer's Docker: said once, not on every target.
      const farDocker = build && w && ds.length;
      return `<div class="stcomp">${lab ? `<div class="stchead">${nodeDot(w)}<strong>${esc(compName(w))}</strong>${w ? "" : '<span class="lh-here">this computer</span>'}</div>` : ""}
        ${vs.map((v) => vmRow(w, v)).join("")}
        ${farDocker ? `<p class="muted asmall stfar">Docker on ${esc(w)} (${ds.length}): a run from here uses this computer's Docker; for ${esc(w)}'s, use <a href="${whereLink(w, "start")}">its own Start page</a>.</p>`
          : ds.map((x) => dockRow(w, x)).join("")}</div>`;
    }).join("");
    return sections || `<p class="muted stnone">${only === "docker" ? "No Docker targets yet." : "No VMs yet."}</p>`;
  };
  // Make one: a VM machine from a blueprint (found there when it's had already), or a Docker
  // target built; optionally with an environment.
  const makeHtml = () => {
    const mk = startState.make ||= { kind: "vm", where: state.where, blueprint: "", desktop: "", env: "", target: "" };
    const comps = startData.lab.map((x) => x.w);
    const docker = mk.kind === "docker";
    return `<div class="stmake">
      <div class="seg"><label><input type="radio" name="mk-kind" value="vm"${docker ? "" : " checked"}>VM</label><label><input type="radio" name="mk-kind" value="docker"${docker ? " checked" : ""}>Docker</label></div>
      <div class="stmgrid">
        ${afld("Computer", `<select id="mk-where">${comps.map((w) => `<option value="${esc(w)}"${w === mk.where ? " selected" : ""}>${esc(compName(w))}${w ? "" : " (this computer)"}</option>`).join("")}</select>`)}
        ${docker ? afld("Target", '<select id="mk-target"></select>') : `${afld("Blueprint", '<select id="mk-bp"><option>…</option></select>')}${afld("Desktop", '<select id="mk-desk"></select>')}`}
        ${afld("Environment", `<select id="mk-env"><option value="">none</option>${(state.where ? [] : startData.envs).filter((e) => !e.problem).map((e) => `<option value="${esc(e.name)}"${e.name === mk.env ? " selected" : ""}>${esc(e.name)}</option>`).join("")}
          ${isCombined(mk.env) ? `<option value="${esc(mk.env)}" selected>${esc(envLabel(mk.env))}</option>` : ""}${state.where ? "" : '<option value="+combine">Combine…</option>'}</select>`)}</div>
      <div class="stmprev" id="mk-prev"></div>
      <div class="row"><button type="button" class="primary" id="mk-add">Add to picks</button><span class="muted asmall" id="mk-why"></span></div></div>`;
  };
  // Its selects filled in for the computer chosen (its blueprints, fetched once), and what it'll do.
  const makeSync = async () => {
    const mk = startState.make;
    await startComputer(mk.where);
    if (startState.tab !== "make" || startState.make !== mk) return;
    const L = startData.lab.find((x) => x.w === mk.where);
    const prev = document.getElementById("mk-prev"), add = document.getElementById("mk-add"), why = document.getElementById("mk-why");
    if (!prev) return;
    const envSel = document.getElementById("mk-env");
    if (mk.kind === "docker") {
      envSel.disabled = !!mk.where;
      envSel.title = mk.where ? "environments go on this computer's Docker (and on any computer's VMs)" : "";
      if (mk.where) mk.env = "";
      const ts = (L?.conts || []).slice().sort((a, b) => a.target.localeCompare(b.target));
      if (!ts.some((x) => x.target === mk.target)) mk.target = (ts.find((x) => !x.built) || ts[0])?.target || "";
      document.getElementById("mk-target").innerHTML = ts.map((x) => `<option value="${esc(x.target)}"${x.target === mk.target ? " selected" : ""}>${esc(x.target)}${x.built ? " (built)" : ""}</option>`).join("");
      const row = ts.find((x) => x.target === mk.target);
      const p = { where: mk.where, kind: "docker", machine: mk.target, env: mk.env };
      const bad = !row ? "no Docker targets there" : pickWhy(p);
      prev.innerHTML = !row ? "" : `<p>${row.built ? `Uses <strong>${esc(row.target)}</strong>, built there already.` : `Builds <strong>${esc(row.target)}</strong>'s image${mk.where ? ` on ${esc(mk.where)}` : ""} first (a few minutes; kept for next time).`}
        ${mk.env ? `Then <strong>${esc(envLabel(mk.env))}</strong>'s tools on it, ${isCombined(mk.env) ? "an image for each level" : "an image of its own"} (built once).` : ""}</p>`;
      add.disabled = !!bad; why.textContent = bad;
      startState.makePick = p;
      return;
    }
    envSel.disabled = false;
    const bps = makeBlueprints(mk.where);
    if (!bps.some((b) => b.name === mk.blueprint)) mk.blueprint = (bps.find((b) => b.name === "debian-13" && b.arch) || bps.find((b) => b.arch) || bps[0])?.name || "";
    const groups = [["linux", "Linux"], ["windows", "Windows"], ["macos", "macOS"]];
    document.getElementById("mk-bp").innerHTML = groups.map(([os, label]) => {
      const list = bps.filter((b) => (b.system?.os || "linux") === os);
      return list.length ? `<optgroup label="${label}">${list.map((b) => `<option value="${esc(b.name)}"${b.name === mk.blueprint ? " selected" : ""}${b.arch ? "" : " disabled"}>${esc(b.name)}${b.description ? ` — ${esc(b.description)}` : ""}${b.arch ? "" : ` (no ${esc(startData.info[mk.where]?.host_arch || "")} image)`}</option>`).join("")}</optgroup>` : "";
    }).join("");
    const bp = bps.find((b) => b.name === mk.blueprint);
    const os = bp?.system?.os || "linux";
    const desks = [...(bp?.desktops || []), ...(os === "linux" ? ["console"] : [])];
    if (!desks.includes(mk.desktop)) mk.desktop = desks[0] || "";
    const dsel = document.getElementById("mk-desk");
    dsel.innerHTML = desks.length ? desks.map((x) => `<option value="${esc(x)}"${x === mk.desktop ? " selected" : ""}>${x === "console" ? "none (console only)" : esc(x)}</option>`).join("") : '<option value="">its own</option>';
    dsel.disabled = !desks.length;
    if (!bp || !bp.arch) { prev.innerHTML = ""; add.disabled = true; why.textContent = bp ? `${bp.name} has no image for ${compName(mk.where)}'s CPU` : "no blueprints there"; return; }
    const desk = os === "linux" ? mk.desktop : "";
    const like = (L?.vms || []).filter((v) => v.catalog === bp.name && (v.desktop || "") === desk && v.arch === bp.arch);
    const have = like.find((v) => v.image) || like[0];
    const name = `${bp.name}${desk ? `-${desk}` : ""}`;
    const p = { where: mk.where, kind: "vm", machine: have?.guest || name, env: mk.env, make: { blueprint: bp.name, desktop: desk, arch: bp.arch } };
    const bad = pickWhy({ ...p, make: undefined }, { os, desktop: desk === "console" ? "console" : "desktop", emulated: false });
    prev.innerHTML = `<p>${have ? `Uses <strong>${esc(have.guest)}</strong>, which ${esc(compName(mk.where))} has already${have.image ? "" : ": built first"}.`
      : `Adds <strong>${esc(name)}</strong> to ${esc(compName(mk.where))} — marked <span class="stnew">made by Start</span> — and builds it first (${desk === "console" ? "a few minutes" : os === "linux" ? "20–60 min" : "an hour or more"}; kept for next time).`}
      ${mk.env ? `Then <strong>${esc(envLabel(mk.env))}</strong>'s tools on it, ${isCombined(mk.env) ? "a layer for each level" : "a layer of its own"} (built once).` : ""}</p>`;
    add.disabled = !!bad; why.textContent = bad;
    startState.makePick = p;
  };
  // Options (3): a run's command and the rest; a manual start's folder and what to show.
  const keepOpts = () => {
    const card = document.getElementById("st-opts");
    if (!card) return;
    card.querySelectorAll("[name]").forEach((el) => { startState.opts[el.name] = el.type === "checkbox" ? el.checked : el.type === "radio" ? (el.checked ? el.value : startState.opts[el.name]) : el.value; });
    if (card.querySelector(".ststeps")) readSteps(card, startState.opts);
  };
  const drawOpts = () => {
    const el = document.getElementById("st-opts");
    const o = startState.opts, act = startState.action;
    if (!act) { el.innerHTML = dimCard(stepNum("review"), "Review", "What it needs, and what's shown when it's ready"); return; }
    if (startState.seq) { el.innerHTML = ""; return; }
    if (act === "build") {
      // Review: the run in sentences first, then the options but Build and test (the Plan is that).
      if (!RUN_OPT_SECS.some(([k]) => k === startState.optSec) || startState.optSec === "build") startState.optSec = "review";
      if (startState.optSec === "files" && !packFiles().length) startState.optSec = "review";
      el.innerHTML = runOptionsHtml(o, startState.optSec, startState.osTab, packFiles(), ["build"],
        ["review", "Review", "The run, line by line: check it, then run it. Change goes to where each is set.", '<div id="st-sum"></div>']);
      drawSummary();
      optSums();
      fitOpts();
      return;
    }
    const term = ["terminal", "copy", "map"].includes(act);
    el.innerHTML = acardHtml(stepNum("review"), act === "check" ? "The check" : "When it's ready", "", `
      ${act === "map" ? `<label class="opt"><input type="checkbox" name="writable"${o.writable ? " checked" : ""}><span><strong>Writable</strong><br>
        <small class="muted">what's done in the machine changes the folder here too; else it's read-only there</small></span></label>` : ""}
      ${act === "check" ? '<p class="muted" style="margin:0">Installed with nobody at the screen, started, and checked: a run with a report for each VM, in Activity.</p>'
        : term ? `<div class="opts"><label class="opt"><input type="radio" name="show" value="terminal"${o.show !== "screen" ? " checked" : ""}><span><strong>Show me a terminal</strong><br><small class="muted">in its folder, below the screen</small></span></label>
          <label class="opt"><input type="radio" name="show" value="screen"${o.show === "screen" ? " checked" : ""}><span><strong>Show me the screen</strong><br><small class="muted">a terminal is a click away</small></span></label></div>`
        : `<p class="muted" style="margin:0">${{ browser: "Its screen, with the browser on the page.", install: "Its screen: installed (Linux), or its installer open (Windows, macOS).", openfile: "Its screen, the file open in its app.",
          run: "Its screen, with the program started once it's installed (or unpacked). How that went, with a screenshot, is a run in Activity." }[act] || ""}</p>`}`);
  };
  // Options' sections (Build and test): one shown, the others' fields kept in the page (hidden);
  // each item in the list says what's set in it.
  const showOptSec = (k) => {
    startState.optSec = k;
    const card = document.getElementById("st-opts");
    card.querySelectorAll("[data-stoptsec]").forEach((b) => { const on = b.dataset.stoptsec === k; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
    card.querySelectorAll("[data-stoptpane]").forEach((x) => { x.hidden = x.dataset.stoptpane !== k; });
    card.querySelectorAll(`[data-stoptpane="${k}"] .CodeMirror`).forEach((cm) => cm.CodeMirror?.refresh());
    optSums();
  };
  // A section's system tabs (All, Linux, macOS, Windows): one field shown, the others kept.
  const showOs = (group, k) => {
    startState.osTab[group] = k;
    const card = document.getElementById("st-opts");
    card.querySelectorAll(`[data-stos^="${group}:"]`).forEach((b) => { const on = b.dataset.stos === `${group}:${k}`; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
    card.querySelectorAll(`[data-stospane^="${group}:"]`).forEach((x) => { x.hidden = x.dataset.stospane !== `${group}:${k}`; });
    card.querySelectorAll(`[data-stospane="${group}:${k}"] .CodeMirror`).forEach((cm) => cm.CodeMirror?.refresh());
  };
  // The steps changed (added, moved, removed, or the command made into them): drawn again.
  const editSteps = (f) => { keepOpts(); f(startState.opts); drawOpts(); drawFoot(); };
  // A pack's file: shown (a custom one: changed here, saved with the recipe).
  const openFile = async (path, isNew = false) => {
    let text = startState.files[path], editable = !data.from.recipe || !!data.from.editable || isNew;
    if (text === undefined && !isNew) {
      const name = mode === "example" ? `example:${arg}` : data.from.recipe;
      try {
        const f = await api(`/recipes/${encodeURIComponent(name)}/files/${path.split("/").map(encodeURIComponent).join("/")}`, { where: "" });
        if (f.binary) { toast(`${path}: not text (${sizeTxt(f.bytes)})`, true); return; }
        text = f.text;
        editable = editable || f.editable;
      } catch (e) { toast(e.message, true); return; }
    }
    const r = await dialog(path, `<textarea name="text" rows="20" data-code="${/\.ps1$/i.test(path) ? "powershell" : /\.py$/i.test(path) ? "python" : "shell"}"${editable ? "" : " readonly"}>${esc(text || "")}</textarea>
      <p class="muted asmall">${editable ? "Saved with the recipe (Save recipe)." : "Built in: saved as a custom copy with the recipe, under a new name."}</p>`, { submit: "Keep", wide: true });
    if (r && r.text !== text) { startState.files[path] = r.text; optSums(); toast(`${path}: kept until the recipe is saved`); }
  };
  const optSums = () => {
    const card = document.getElementById("st-opts");
    if (!card?.querySelector(".stoptnav")) return;
    keepOpts();
    const sums = runOptSums(startState.opts, startState.picks, packFiles());
    for (const [k, [text, cls]] of Object.entries(sums)) {
      const x = card.querySelector(`[data-sum="${k}"]`);
      if (x) { x.textContent = text; x.className = `stoptsum ${cls || "muted"}`; }
      card.querySelector(`[data-stoptsec="${k}"]`)?.classList.toggle("set", cls === "set");
    }
    showCmd();
    showFile();
    if (startState.step === "review" && !document.activeElement?.closest?.("#st-sum")) drawSummary();
  };
  // As a command: the run's `wjtest run` line, in its (read-only) editor.
  const showCmd = () => {
    const ta = document.querySelector("#st-opts .nr-cmdta");
    if (!ta) return;
    const text = runCommandLine(runValues());
    if (ta.value !== text) setCode(ta, text);
  };
  // ---- 2 Plan: what runs, one run's steps in order ----
  const P = startState.plan;
  const QUICK = [["cmake", "cmake -B build && cmake --build build && ctest --test-dir build --output-junit junit.xml"], ["make", "make && make check"],
    ["npm", "npm ci && npm test"], ["pytest", "python3 -m venv .v && .v/bin/pip install -q -e '.[test]' pytest && .v/bin/pytest --junitxml=junit.xml"],
    ["cargo", "cargo build && cargo test"]];
  const sysChips = (l) => (l ? l.map((o) => `<span class="plsys">${SYSTEM_LABEL[o]}</span>`).join("") : '<span class="plsys any">any system</span>');
  const stepHtml = (i, j, st) => {
    const os = Array.isArray(st.os) ? st.os : st.os ? [st.os] : [];
    return `<div class="plstep${st.off ? " off" : ""}">
      ${isPrep(st) ? '<p class="muted asmall plprep">Made into the machine\'s layer (its tools), with the steps on its system</p>' : ""}
      <div class="plsteprow"><input class="text plname" data-plname="${i}:${j}" value="${esc(st.name || "")}" placeholder="step name" aria-label="Step name" autocomplete="off">
        <span class="ploses">${OSES.map(([o, t]) => `<label title="Runs on ${t} machines"><input type="checkbox" data-plos="${i}:${j}:${o}"${!os.length || os.includes(o) ? " checked" : ""}> ${t}</label>`).join("")}</span>
        <select data-plshell="${i}:${j}" title="Its shell (default: sh; PowerShell on Windows)" aria-label="Shell">${["", "sh", "bash", "pwsh", "cmd", "msys2", "vsdev"].map((x) => `<option value="${x}"${(st.shell || "") === x ? " selected" : ""}>${x || "default shell"}</option>`).join("")}</select>
        <button type="button" class="stx" data-plsteprm="${i}:${j}" title="Remove this step" aria-label="Remove this step">×</button></div>
      ${st.script ? `<p class="muted asmall">runs the pack's script <code>${esc(st.script)}</code></p>`
        : `<textarea class="mono plrun" rows="${Math.min(8, Math.max(2, String(st.run || "").split("\n").length))}" data-plrun="${i}:${j}" spellcheck="false" placeholder="the command" aria-label="Command">${esc(st.run || "")}</textarea>`}</div>`;
  };
  const drawPlan = () => {
    const el = document.getElementById("st-plan");
    if (!el || startState.action !== "build") return;
    const head = P.busy ? `<span class="muted">${esc(P.said)}</span>`
      : P.looked ? `<span class="muted">${esc(P.said)}</span> <button type="button" class="linkish" data-plook="1">Look again</button>` : "";
    const rows = P.rows.map((r, i) => {
      const first = r.steps.find((x) => x.run || x.script);
      const sum = r.about || (first ? String(first.run || first.script).trim().split("\n")[0] : "no command yet");
      const left = r.left.length ? `<span class="sgleft" title="${esc(r.left.join("\n"))}">${r.left.length} left out</span>` : "";
      // Its parts, a tick each, and Try it: what of the row runs (a row of one step: its command).
      const parts = rowParts(r), ts = tryState(r);
      const sysOf = (l) => (l ? ` <span class="plpartos">${l.map((o) => SYSTEM_LABEL[o]).join(", ")}</span>` : "");
      const makers = tryMakers(r).join(", ");
      const partsHtml = parts.length > 1 || ts ? `<div class="plparts">${parts.map((p, k) => `<button type="button" class="plpart${p.on ? " on" : ""}"
          data-plpart="${i}:${k}" aria-pressed="${p.on}" title="${p.on ? "Leave it out" : "Run it"}">${esc(p.name)}${sysOf(p.oses)}</button>`).join("")}${ts
        ? `<button type="button" class="plpart try${ts === "on" ? " on" : ""}" data-pltry="${i}" aria-pressed="${ts === "on"}"${ts === "blocked" ? " disabled" : ""}
          title="${ts === "blocked" ? `It installs what ${esc(makers)} makes: tick ${makers.includes(",") ? "one of them" : "it"} first`
            : `${ts === "on" ? "Leave it out" : "Run it"}: after the build, with nobody at the screen, what it made installed on a fresh machine, started and checked, a screenshot; the machine released after (Review › Install check). To try it interactively: Try it, on the run's page`}">Install check</button>` : ""}</div>` : "";
      return `<li class="plrow${r.ticked ? " on" : ""}${r.open ? " open" : ""}" data-plrow="${i}">
        <div class="plhead"><span class="stgrip plgrip" title="Drag to reorder" aria-hidden="true">⠿</span>
          <label class="pltick" title="${r.ticked ? "Leave it out" : "Run it"}"><input type="checkbox" data-pltick="${i}"${r.ticked ? " checked" : ""} aria-label="Run ${esc(r.title)}"></label>
          <button type="button" class="linkish pltitle" data-plopen="${i}" aria-expanded="${r.open}">${esc(r.title)}</button>
          <span class="muted plfrom">${esc(r.from)}</span>${sysChips(rowSystems(r, startData.lab))}${left}<span class="spacer"></span>
          <button type="button" class="linkish plmore" data-plopen="${i}">${r.open ? "close" : `${r.steps.length} step${r.steps.length === 1 ? "" : "s"}`}</button>
          ${r.own ? `<button type="button" class="stx" data-plrm="${i}" title="Remove" aria-label="Remove">×</button>` : ""}</div>
        ${partsHtml}
        ${r.open ? `<div class="plsteps">${r.steps.map((st, j) => stepHtml(i, j, st)).join("")}
            <button type="button" class="linkish" data-plstepadd="${i}">+ another step</button></div>` : partsHtml ? "" : `<div class="muted plsum">${esc(sum)}</div>`}</li>`;
    }).join("");
    const empty = !P.rows.length;
    el.innerHTML = acardHtml(stepNum("plan"), "Plan", "", `
      ${empty && !P.looked && !P.busy ? `<div class="plempty"><p>Wjtest can look through the project for what it can build and test: its <code>wjtest.toml</code>, its CI workflows, its build files.</p>
          <button type="button" class="primary" data-plook="1">Look at the project</button>
          <button type="button" class="linkish" data-pladd="1">or write a custom command</button></div>` : ""}
      ${head ? `<div class="plstatus">${head}</div>` : ""}
      ${rows ? `<ol class="plrows">${rows}</ol>` : ""}
      ${P.looked && !P.rows.some((r) => !r.own) ? `<p class="muted asmall">Nothing recognised at its top. Start from one of these, or write a custom one:
          ${QUICK.map(([k]) => `<button type="button" class="linkish" data-plquick="${k}">${k}</button>`).join(" · ")}</p>` : ""}
      ${!empty || P.looked ? `<div class="pladd"><button type="button" class="linkish" data-pladd="1">+ Add a custom step</button>
</div>` : ""}`);
  };
  // Looking at the project: everything it found, as rows, none ticked (custom rows stay).
  const lookAtProject = async () => {
    const x = runValues();
    if (!x.git && !x.source) { showStep("source"); msg("what to test first (1)"); return; }
    if (P.busy) return;
    Object.assign(P, { busy: true, said: "asking…" });
    drawPlan();
    let rec;
    try {
      rec = await api("/runs/detect", { method: "POST", body: x.source ? { source: x.source } : { git: x.git, ref: x.ref }, where: "" });
      const t0 = Date.now();
      while (rec.state === "working") {
        if (routeLeft(me)) return;
        P.said = `${rec.step}… ${Math.round((Date.now() - t0) / 1000)} s`;
        drawPlan();
        await new Promise((ok) => setTimeout(ok, 700));
        rec = await api(`/runs/detect/${rec.id}`, { where: "", quiet: true }).catch(() => rec);
      }
    } catch (e) { rec = { state: "failed", error: e.message }; }
    if (routeLeft(me)) return;
    // Not rows: an example (a recipe of its own, with files), a sequence (separate runs: Recipes runs it).
    const cs = rec.state === "failed" ? [] : (rec.result?.suggest?.candidates || []).filter((c) => c.kind !== "example" && !c.items);
    const ex = (rec.result?.suggest?.candidates || []).find((c) => c.kind === "example");
    const own = P.rows.filter((r) => r.own || r.id === "recipe");
    const ticked = new Set(P.rows.filter((r) => r.ticked).map((r) => r.id));
    P.rows = [...own, ...cs.map(rowOf).map((r) => ({ ...r, ticked: ticked.has(r.id) }))];
    const froms = [...new Set(cs.map((c) => c.from))];
    Object.assign(P, { busy: false, looked: true, example: ex?.example || "",
      said: rec.state === "failed" ? rec.error : cs.length ? `found ${cs.length} in ${froms.join(", ")}${rec.how === "cache" ? " (wjtest's copy)" : ""}: tick what to run` : "found nothing it knows" });
    drawPlan();
    if (ex) toast(`wjtest's example ${ex.example} builds this repository: Start › Examples`);
  };
  // The ticked rows into the run: its steps always; its other fields unless the user changed them
  // since they were filled (P.applied: what was put there). Then its machines, unless the user
  // picked them by hand.
  const applyPlan = () => {
    const m = mergePlan(P.rows, startData.lab);
    P.left = m.left;
    P.noTry = m.noTry;
    keepOpts();
    const o = startState.opts, r = m.recipe, f = formFields(r);
    const pkt = !r.packages ? "" : Array.isArray(r.packages) ? r.packages.join(", ") : Object.entries(r.packages).map(([k, v]) => `${k}=${v.join(",")}`).join(" ");
    const vals = { toolsets: f.toolsets, toolsets_linux: f.toolsets_linux, toolsets_macos: f.toolsets_macos, toolsets_windows: f.toolsets_windows,
      packages: pkt, artifacts: (r.artifacts || []).join(", "), timeout: r.timeout || "", env: Object.entries(r.env || {}).map(([k, v]) => `${k}=${v}`).join("\n"),
      params: f.params, try_app_linux: f.try_app_linux, try_app_macos: f.try_app_macos, try_app_windows: f.try_app_windows,
      // The install check the Plan leaves in ([install], [try]): what it installs, how long it waits.
      install_linux: f.install_linux, install_macos: f.install_macos, install_windows: f.install_windows, install_android: f.install_android,
      install_args_windows: f.install_args_windows, try_wait: f.try_wait, try_window: f.try_window, try_args: f.try_args,
      setup_windows: r.on_os?.windows?.setup || "", dir: r.dir || "", lfs: !!r.lfs };
    for (const [k, v] of Object.entries(vals)) {
      const was = o[k] ?? "";
      if (was === "" || was === false || was === P.applied[k]) { o[k] = v; P.applied[k] = v; }
    }
    if (r.submodules) o.submodules = true;
    Object.assign(o, { steps: r.steps, command: "", command_linux: "", command_macos: "", command_windows: "" });
    drawWhere(); drawOpts(); drawFoot();
  };
  // The plan's machines, picked as Machines opens (not before: the plan's tab picks nothing),
  // until the user picks or drops one.
  const pickForPlan = () => {
    if (P.picksTouched || startState.action !== "build" || !P.rows.some((r) => r.ticked)) return;
    startState.picks = suggestMachines(P.rows, startData.lab).map((g) => g.tick?.p).filter(Boolean).map((p) => ({ ...p }));
    for (const s of mergePlan(P.rows, startData.lab).on) {
      const p = pickOf(s, startData.lab);
      if (p && !startState.picks.some((x) => pickKey(x) === pickKey(p))) pickBySpec(s);
    }
  };
  let planLater = 0;
  const applyPlanSoon = () => { clearTimeout(planLater); planLater = setTimeout(applyPlan, 300); };
  const planAt = (v) => { const [i, j, os] = String(v).split(":"); return { row: P.rows[Number(i)], st: P.rows[Number(i)]?.steps[Number(j)], os }; };
  const planPage = $main.querySelector(".startpage");
  planPage.addEventListener("input", (ev) => {
    const t = ev.target;
    if (t.dataset.plrun || t.dataset.plname) {
      const { st } = planAt(t.dataset.plrun || t.dataset.plname);
      if (st) st[t.dataset.plrun ? "run" : "name"] = t.value;
      applyPlanSoon();
    }
  });
  planPage.addEventListener("change", (ev) => {
    const t = ev.target;
    if (t.dataset.pltick) {
      const row = P.rows[Number(t.dataset.pltick)];
      row.ticked = t.checked;
      // Ticked with every part left out: its parts back (an optional one stays out, unless all are).
      if (row.ticked && !rowParts(row).some((x) => x.on)) {
        const back = row.steps.filter((st) => !isPrep(st) && !st.optional);
        (back.length ? back : row.steps).forEach((st) => { delete st.off; });
      }
      drawPlan(); applyPlan(); return;
    }
    if (t.dataset.plshell) { const { st } = planAt(t.dataset.plshell); if (t.value) st.shell = t.value; else delete st.shell; applyPlan(); return; }
    if (t.dataset.plos) {
      const { st, os } = planAt(t.dataset.plos);
      let l = Array.isArray(st.os) ? st.os : st.os ? [st.os] : OSES.map(([x]) => x);
      l = t.checked ? [...new Set([...l, os])] : l.filter((x) => x !== os);
      if (!l.length) { t.checked = true; toast("a step runs on one system at least", true); return; }
      if (l.length === 3) delete st.os; else st.os = l.length === 1 ? l[0] : OSES.map(([x]) => x).filter((x) => l.includes(x));
      drawPlan(); applyPlan();
    }
  });
  // Dragging a row (by its handle, or anywhere on it but its controls): the row follows the
  // pointer, the others slide out of its way, and it settles where it's let go.
  let drag = null;
  const dragMove = (ev) => {
    const d = drag;
    if (!d || ev.pointerId !== d.id) return;
    const dy = ev.clientY - d.y0;
    if (!d.started) {
      if (Math.abs(dy) < 4) return;
      d.started = true;
      d.li.classList.add("dragging");
      d.li.parentElement.classList.add("sorting");
      document.body.classList.add("pldragging");
    }
    ev.preventDefault();
    const R = d.rects, f = d.from, top = R[0].top - 40, bottom = R[R.length - 1].bottom + 40;
    const y = Math.max(top - R[f].top, Math.min(bottom - R[f].bottom, dy));
    d.li.style.transform = `translateY(${y}px)`;
    const mid = (i) => R[i].top + R[i].height / 2, c = mid(f) + y;
    let to = f;
    for (let i = f + 1; i < R.length; i++) if (c > mid(i)) to = i;
    for (let i = f - 1; i >= 0; i--) if (c < mid(i)) to = i;
    d.to = to;
    const gap = R[f].height + d.gap;
    d.items.forEach((x, i) => {
      if (i === f) return;
      x.style.transform = f < i && i <= to ? `translateY(${-gap}px)` : to <= i && i < f ? `translateY(${gap}px)` : "";
    });
  };
  const dragEnd = (ev) => {
    const d = drag;
    if (!d || ev.pointerId !== d.id) return;
    drag = null;
    document.body.classList.remove("pldragging");
    if (!d.started) return;
    const R = d.rects, f = d.from, to = d.to;
    const end = to > f ? R[to].bottom - R[f].bottom : to < f ? R[to].top - R[f].top : 0;
    d.li.classList.add("settling");
    d.li.style.transform = `translateY(${end}px)`;
    setTimeout(() => {
      if (to !== f) { const [r] = P.rows.splice(f, 1); P.rows.splice(to, 0, r); }
      drawPlan();
      if (to !== f) applyPlan();
    }, 160);
  };
  planPage.addEventListener("pointerdown", (ev) => {
    const li = ev.target.closest?.(".plrow");
    if (ev.button !== 0 || !li || drag) return;
    if (ev.target.closest("input, button, textarea, select, label, a, .plsteps")) return;
    const items = [...li.parentElement.children], rects = items.map((x) => x.getBoundingClientRect());
    drag = { li, items, rects, from: items.indexOf(li), to: items.indexOf(li), y0: ev.clientY, id: ev.pointerId, started: false,
      gap: rects.length > 1 ? rects[1].top - rects[0].bottom : 6 };
    ev.preventDefault();      // no text selected on the way
  });
  document.addEventListener("pointermove", dragMove);
  document.addEventListener("pointerup", dragEnd);
  document.addEventListener("pointercancel", dragEnd);
  state.cleanup.push(() => {
    document.removeEventListener("pointermove", dragMove);
    document.removeEventListener("pointerup", dragEnd);
    document.removeEventListener("pointercancel", dragEnd);
    document.body.classList.remove("pldragging");
  });
  // ---- 4 Review: the run in sentences, each with change; the details under it ----
  const drawSummary = () => {
    const seqEl = document.getElementById("st-seq"), el = document.getElementById("st-sum");
    if (seqEl) seqEl.innerHTML = "";
    if (startState.seq && seqEl) {
      const sq = startState.seq, el = seqEl;
      el.innerHTML = acardHtml(stepNum("review"), "Review", "", `
        <ol class="stseq">${sq.sequence.map((x, i) => `<li><strong>${esc(x.name || x.run || `run ${i + 1}`)}</strong> <span class="muted">${esc(x.run ? `the recipe ${x.run}` : [x.on || []].flat().join(", "))}</span></li>`).join("")}</ol>
        <p class="muted asmall"><code>${esc(sq.from || "")}</code> ${infoTip("Each starts when the one before passes. Changed in this file.")}</p>`);
      return;
    }
    if (!el || startState.action !== "build") return;
    keepOpts();
    const o = startState.opts, sums = runOptSums(o, startState.picks, packFiles());
    const steps = (o.steps || []).filter((x) => String(x.run || x.script || "").trim());
    const need = planSystems(P.rows, startData.lab);
    const have = new Set(startState.picks.map((p) => systemOf(p, startData.lab)).filter(Boolean));
    const missing = Object.entries(need).filter(([sys, v]) => v === "needed" && !have.has(sys)).map(([sys]) => SYSTEM_LABEL[sys]);
    const src = startState.kind === "folder" ? `Copies the folder <code>${esc(inEl.value.trim())}</code> (its files git doesn't ignore)`
      : `Clones <code>${esc(inEl.value.trim() || "…")}</code>${refEl.value.trim() ? ` at <code>${esc(refEl.value.trim())}</code>` : ""}`;
    const line = (label, html, to, cls = "") => `<div class="sumrow ${cls}"><span class="sumlabel">${label}</span><span class="sumval">${html}</span>
      <button type="button" class="linkish" data-sumto="${to}">change</button></div>`;
    const nav = document.querySelector('#st-opts [data-sum="review"]');
    if (nav) {
      const bad = !steps.length ? "no steps" : !startState.picks.length ? "no machines" : missing.length ? `no ${missing.join(", ")} machine` : "";
      nav.textContent = bad || `${steps.length} step${steps.length === 1 ? "" : "s"} · ${startState.picks.length} machine${startState.picks.length === 1 ? "" : "s"}`;
      nav.className = `stoptsum ${bad ? "bad" : "muted"}`;
    }
    el.innerHTML = `
      ${line("Source", src, "source")}
      ${line("Machines", startState.picks.length ? esc(startState.picks.map((p) => pickSpec(p).replace(/^vm:|^docker:/, "")).join(", "))
        + (missing.length ? ` <span class="bad">· none for ${esc(missing.join(", "))}: its steps for it won't run</span>` : "") : '<span class="bad">none picked</span>', "where")}
      ${line("Steps", steps.length ? `<ol class="sumsteps">${steps.map((x) => `<li>${esc(x.name || "step")} <span class="muted">${esc(x.os ? [x.os].flat().map((k) => SYSTEM_LABEL[k]).join(", ") : "every machine")}</span></li>`).join("")}</ol>`
        : '<span class="bad">none yet</span>', "plan")}
      ${P.left?.length ? `<div class="sumrow"><span class="sumlabel">Left out</span><span class="sumval warn" title="${esc(P.left.join("\n"))}">${esc(P.left.slice(0, 2).join("; "))}${P.left.length > 2 ? ` +${P.left.length - 2}` : ""}</span><span></span></div>` : ""}
      ${line("Tools", esc(sums.packages[0]), "opt:packages")}
      ${line("Keeps", esc(sums.artifacts[0]), "opt:artifacts")}
      ${line("Install check", P.noTry ? '<span class="muted">left out (Plan); Try it is on the run\'s page</span>' : esc(sums.try[0]), P.noTry ? "plan" : "opt:try")}
      ${line("Run", esc([sums.run[0], sums.variables[0] !== "none" ? `variables: ${sums.variables[0]}` : ""].filter(Boolean).join(" · ")), "opt:run")}`;
  };
  let sumLater = 0;
  const optSumsSoon = () => { clearTimeout(sumLater); sumLater = setTimeout(optSums, 150); };
  // Beside the tabs: a recipe's name, Save recipe, the button; under them, what it'll do.
  const drawFoot = () => {
    const el = document.getElementById("st-bar");
    if (startState.busy) return;
    const act = startState.action, n = startState.picks.length;
    // Under the tabs: what's decided so far, a chip each (a click goes to its step).
    const nsteps = (startState.opts.steps || []).filter((x) => String(x.run || x.script || "").trim()).length;
    const chip = (k, t, title = t) => `<button type="button" class="stchip" data-sttab="${k}" title="${esc(title)}">${esc(t)}</button>`;
    const kind = (START_KINDS.find(([k]) => k === startState.kind) || ["", ""])[1];
    const names = startState.picks.map((p) => p.machine || pickSpec(p));
    const chipsEl = document.getElementById("st-chips");
    const ap = startState.kind === "apk" ? apkPicked() : [];
    const apNames = ap.map((c) => c.spec);
    if (chipsEl) chipsEl.innerHTML = [kind && chip("source", kind, inEl.value.trim()), act && chip("source", START_LABEL[act] || act),
      ap.length && chip("where", ap.length <= 2 ? apNames.join(", ") : `${ap.length} devices`, apNames.join(", ")),
      act === "build" && nsteps && chip("plan", `${nsteps} step${nsteps === 1 ? "" : "s"}`),
      n && chip("where", n <= 2 ? names.join(", ") : `${n} machines`, names.join(", "))].filter(Boolean).join("");
    // Back and Next: the steps in order; Next stands out once this step has what it needs.
    const navEl = document.getElementById("st-nav");
    if (navEl) {
      const ks = stepsShown(), i = ks.indexOf(startState.step);
      const ok = { source: !!(inEl.value.trim() || startState.upload) && !!act, plan: nsteps > 0, ...(startState.kind === "apk" ? { where: ap.length > 0 } : {}),
        where: n > 0 && !startState.picks.some((p) => pickWhy(p, startData.lab.find((x) => x.w === p.where)?.vms.find((v) => v.guest === p.machine))) }[startState.step];
      navEl.innerHTML = `<button type="button" data-sttab="${ks[i - 1] || ""}"${i > 0 ? "" : " disabled"}>← Back</button>
        ${i < ks.length - 1 ? `<button type="button" data-sttab="${ks[i + 1]}"${ok ? ' class="primary"' : ""} title="${esc(stepLabel(ks[i + 1]))}">Next →</button>` : ""}`;
    }
    const msgEl = document.querySelector(".st-msg");
    // Nothing to do yet: the bar as it will be, disabled (it takes its room from the start).
    if (!act) {
      if (msgEl) msgEl.textContent = "";
      el.innerHTML = `<input name="st-save" class="text" placeholder="Recipe name" disabled aria-label="Recipe name">
        <button type="button" disabled>Save recipe</button><button type="button" class="primary" disabled>Start</button>`;
      return;
    }
    if (startState.kind === "apk") {
      const todo = ap.filter((c) => c.todo).length;
      if (msgEl) msgEl.textContent = !ap.length ? `Pick a device (${stepNum("where")})` : `${ap.length} device${ap.length === 1 ? "" : "s"}${todo ? ` · ${todo} with something built first` : ""}`;
      el.innerHTML = `<input name="st-save" class="text" placeholder="Recipe name" disabled aria-label="Recipe name">
        <button type="button" disabled title="Not for an Android app">Save recipe</button>
        <button type="button" class="primary" data-ststart="1"${ap.length ? "" : " disabled"} title="${esc(ap.length ? `${START_LABEL[act]} on ${apNames.join(", ")}` : "Pick a device first")}">${esc(START_LABEL[act] || "Start")}</button>`;
      return;
    }
    const work = startState.picks.map(pickWork).filter(Boolean).length;
    const bad = startState.picks.some((p) => pickWhy(p, startData.lab.find((x) => x.w === p.where)?.vms.find((v) => v.guest === p.machine)));
    const label = startState.seq ? `Run its ${startState.seq.sequence.length} runs` : START_STEPS[act] || "Start";
    const info = startState.seq ? "" : act === "build" && !nsteps ? `What runs? (${stepNum("plan")} Plan)`
      : !n ? `Pick the machines (${stepNum("where")})` : `${n} machine${n === 1 ? "" : "s"}${work ? ` · ${work} to make or build first: it starts once they're ready` : ""}`;
    if (msgEl) msgEl.textContent = info;
    el.innerHTML = `<input name="st-save" class="text" value="${esc(startState.opts.save || "")}" placeholder="Recipe name" pattern="[A-Za-z0-9][A-Za-z0-9._-]*" autocomplete="off" aria-label="Recipe name">
        <button type="button" data-stsave="1"${startState.upload ? ' disabled title="an uploaded file isn\'t kept: a recipe needs a link or a path"' : ""}>Save recipe</button>
        <button type="button" class="primary" data-ststart="1"${!startState.seq && (!n || bad) ? " disabled" : ""}>${esc(label)}</button>`;
    optSums();
  };
  // A combination's check answered (envCheck): its picks and chips say so.
  startState.redraw = () => {
    if (routeLeft(me) || startState.busy) return;
    // Not under someone typing or choosing in Where: again in a moment.
    if (document.activeElement?.closest?.("#st-where") && /^(INPUT|SELECT)$/.test(document.activeElement.tagName)) {
      clearTimeout(startState.redrawLater);
      startState.redrawLater = setTimeout(() => startState.redraw?.(), 1000);
      return;
    }
    drawWhere(); drawFoot();
  };
  state.cleanup.push(() => { startState.redraw = null; });
  // The run's values, as /runs/start and recipes take them (on: the picks' spellings).
  const runValues = () => {
    keepOpts();
    const o = startState.opts, isDir = startState.kind === "folder", g = startGitOf(inEl.value);
    const on = startState.picks.filter((p) => !p.make).map(pickSpec);
    listOf(o.images).forEach((x) => on.push(`image:${x}`));
    return { kind: isDir ? "dir" : "git", git: isDir ? "" : g.git, ref: isDir ? "" : refEl.value.trim() || g.ref, source: isDir ? inEl.value.trim() : "",
      on, command: (o.command || "").trim(), packages: (o.packages || "").trim(), artifacts: (o.artifacts || "").trim(), setup: (o.setup || "").trim(),
      env: o.env || "", after: (o.after || "").trim(), timeout: (o.timeout || "").trim(), keep: !!o.keep, keep_failed: !!o.keep_failed, save: (document.querySelector("input[name=st-save]")?.value || "").trim(),
      setup_windows: (o.setup_windows || "").trim(), command_windows: o.steps?.length ? "" : (o.command_windows || "").trim(),
      ...(o.steps?.length ? { command: "" } : {}), ...recipeKeys(o, data.from),
      // The install check left out in the Plan: --no-try. [try] and [install] still go with the
      // run, for its page's Try it (which program to start, and which file).
      no_try: startState.action === "build" && !!P.noTry };
  };
  const msg = (t) => { const m = document.querySelector(".st-msg"); if (m) m.textContent = t; };
  // Start it: the picks ready already straight to their computers (or the run); else staged here.
  const go = async () => {
    keepOpts();
    if (startState.kind === "apk") return goApk();
    if (startState.seq) {
      // A sequence recipe: its runs, by its name, one after another.
      try {
        const jobs = await api(`/recipes/${encodeURIComponent(startState.seq.name)}/run`, { method: "POST", body: {}, where: "" });
        toast(`started: ${jobs.length} runs, one after another`);
        location.hash = whereLink("", `job/${jobs[0].id}`);
      } catch (e) { msg(e.message); }
      return;
    }
    const act = startState.action, picks = startState.picks;
    if (act === "build" && !(startState.opts.steps || []).some((x) => String(x.run || x.script || "").trim())) { showStep("plan"); msg("what runs? tick a step, or write one"); return; }
    if (!picks.length) { showStep("where"); msg(`pick the machines (${stepNum("where")})`); return; }
    // An environment's pick goes through the staged start too, when ready: the direct start takes
    // machines only, so its layer is found there (nothing built again), not left out.
    const staged = picks.some((p) => pickWork(p) || (act !== "build" && p.env));
    if (act === "build") {
      const x = runValues();
      if (!x.git && !x.source) { showStep("source"); msg("a repository or a folder (1)"); return; }
      if (packFiles().length && x.steps?.some((st) => st.script || (st.files || []).length)) {
        // A pack's steps read its files, which are in its folder: the recipe runs by its name (a custom one
        // saved first, with what's changed here), on the machines picked.
        const own = !!data.from.editable && x.save === data.from.recipe;
        const name = own ? data.from.recipe : mode === "example" && !Object.keys(startState.files).length ? `example:${arg}` : "";
        if (!name) { msg("its steps run the pack's files: save it as a custom recipe (Save recipe), then run it"); return; }
        if (staged) { msg("make the machines first (start once without the pack), or pick existing machines"); return; }
        try {
          if (own && !(await saveRecipe(true))) return;
          const job = await api(`/recipes/${encodeURIComponent(name)}/run`, { method: "POST", body: { on: x.on }, where: "" });
          toast(`started: ${job.title || job.id}`);
          location.hash = whereLink("", `job/${job.id}`);
        } catch (e) { msg(e.message); }
        return;
      }
      if (!staged) {
        try {
          const job = await api("/runs/start", { method: "POST", body: x, where: "" });
          toast(`started: ${job.title || job.id}`);
          location.hash = whereLink("", `job/${job.id}`);
        } catch (e) { msg(e.message); }
        return;
      }
      return stagedGo({ mode: "run", request: { ...x, on: x.on.filter((s) => s.startsWith("image:")) }, picks });
    }
    const req = startRequest(inEl.value, refEl.value);
    if (req.path && startState.kind === "folder" && picks.some((p) => p.where)) { msg("a folder of this computer can't go to another computer yet: pick this computer's machines"); return; }
    // What it brings in, each computer gets: a dropped file sent again, a path here sent on.
    const uploads = {};
    try {
      for (const w of [...new Set(picks.map((p) => p.where))].filter(Boolean)) {
        if (startState.upload) {
          msg(`sending ${startState.upload.name} to ${w}…`);
          uploads[w] = (await uploadFile(startState.file, (pct) => msg(`sending ${startState.upload.name} to ${w}: ${pct}%`), w)).id;
        } else if (req.path) {
          msg(`sending ${req.path.split(/[/\\]/).pop()} to ${w}…`);
          uploads[w] = (await api("/uploads/forward", { method: "POST", local: true, body: { path: req.path, node: w } })).id;
        }
      }
    } catch (e) { msg(e.message); return; }
    const show = startState.opts.show || "";
    if (staged) return stagedGo({ mode: "start", request: req, picks, uploads, show });
    const done = [];
    try {
      const by = new Map();
      for (const p of picks) { if (!by.has(p.where)) by.set(p.where, []); by.get(p.where).push(p.kind === "docker" ? `container:${p.machine}` : p.machine); }
      for (const [w, on] of by) {
        const one = { ...req, on };
        if (w && uploads[w]) { delete one.path; one.upload = uploads[w]; }
        msg(`starting${by.size > 1 ? ` on ${compName(w)}` : ""}…`);
        done.push({ w, r: await startNow(one, show, w) });
      }
    } catch (e) { msg(e.message); return; }
    startGo(done, act);
  };
  // An Android app: sent to the device's computer (as a start's file is), then its job there.
  const goApk = async () => {
    const picks = apkPicked();
    if (!picks.length) return;
    const req = startRequest(inEl.value, refEl.value);
    const name = startState.upload?.name || (req.url || req.path || "").split(/[?#]/)[0].split(/[/\\]/).pop();
    // What each computer takes: a link as it is; a file sent there once (as a start's is).
    const sent = new Map();
    const srcOf = (w) => {
      if (req.url) return { url: req.url };
      if (!w) return startState.upload ? { upload: startState.upload.id } : { path: req.path };
      if (!sent.has(w)) {
        sent.set(w, (startState.upload ? uploadFile(startState.file, () => {}, w) : api("/uploads/forward", { method: "POST", local: true, body: { path: req.path, node: w } }))
          .then((r) => ({ upload: r.id })));
      }
      return sent.get(w);
    };
    const licenses = picks.some((c) => c.w) ? await apkLicences() : {};
    startState.busy = "apk";
    document.querySelector(".startpage")?.classList.add("stbusy");
    apkGo(me, { srcOf, picks, check: startState.action === "apkcheck", name, licenses }, document.getElementById("st-foot"), () => {
      startState.busy = null;
      document.querySelector(".startpage")?.classList.remove("stbusy");
      document.getElementById("st-foot").innerHTML = "";
      draw();
    });
  };
  // Staged: this computer makes what's missing, then starts; the page shows how it goes.
  const stagedGo = async (body) => {
    let rec;
    try {
      rec = await api("/start/staged", { method: "POST", local: true, body: { mode: body.mode, request: body.request,
        picks: body.picks.map(({ where, kind, machine, env, make }) => ({ where, kind, machine, env, ...(make ? { make } : {}) })), uploads: body.uploads || {} } });
    } catch (e) { msg(e.message); return; }
    startState.busy = rec.id;
    document.querySelector(".startpage")?.classList.add("stbusy");
    const foot = document.getElementById("st-foot");
    const poll = async () => {
      if (routeLeft(me) || startState.busy !== rec.id) return;
      try { rec = await api(`/start/staged/${rec.id}`, { local: true, quiet: true }); } catch (_) { /* again */ }
      const progs = await Promise.all(rec.picks.map((p) => (p.job ? api(`/jobs/${encodeURIComponent(p.job)}/status`, { where: p.job_where, quiet: true }).catch(() => null) : null)));
      if (routeLeft(me)) return;
      foot.innerHTML = stagedHtml(rec, progs);
      if (rec.state === "started") {
        startState.busy = null;
        if (rec.mode === "run") { toast("started: the run"); location.hash = whereLink("", `job/${rec.job}`); return; }
        for (const { w, r } of rec.results) startHandoff(r, body.show || "", w);
        startGo(rec.results, startState.action);
        return;
      }
      if (rec.state === "failed") return;
      setTimeout(poll, 1500);
    };
    poll();
  };
  // Another source (or branch): what the Plan found was another project's; looked at again on
  // arriving there (custom rows stay).
  const sourceChanged = () => {
    if (!P.looked) return;
    P.rows = P.rows.filter((r) => r.own || r.id === "recipe");
    Object.assign(P, { looked: false, said: "" });
    applyPlan();
  };
  // Events: the page's own, delegated.
  inEl.addEventListener("change", sourceChanged);
  refEl.addEventListener("change", sourceChanged);
  inEl.addEventListener("input", () => {
    if (startState.upload) { Object.assign(startState, { upload: null, file: null }); upEl.innerHTML = ""; }
    if (!startState.kindSet) startState.kind = startDetect(inEl.value);
    draw();
  });
  inEl.addEventListener("change", async () => {
    // A branch's page on a git host: the repository, and its branch.
    const g = startGitOf(inEl.value);
    if (startState.kind === "git" && g.ref && !refEl.value) { inEl.value = g.git; refEl.value = g.ref; drawFoot(); }
  });
  // The ref's list (▾): the repository's branches and tags, asked of it only when opened (once
  // per repository while the page is open); one picked goes in the field.
  const showRefs = async () => {
    const list = document.getElementById("st-refs");
    const url = startGitOf(inEl.value).git;
    if (!/^https?:\/\//.test(url)) { list.innerHTML = '<div class="muted strefnote">A repository\'s https:// link first</div>'; return; }
    const item = (x, note = "") => `<button type="button" data-stref="${esc(x)}">${esc(x)}${note ? ` <span class="muted">${note}</span>` : ""}</button>`;
    const fill = (r) => {
      // Tags first (newest version at the top), then the branches.
      list.innerHTML = [r.tags.length ? `<div class="strefhead">Tags</div>${r.tags.map((x) => item(x)).join("")}` : "",
        r.branches.length ? `<div class="strefhead">Branches</div>${[r.default, ...r.branches.filter((x) => x !== r.default)].filter(Boolean).map((x) => item(x, x === r.default ? "default" : "")).join("")}` : ""].join("") || '<div class="muted strefnote">No branches or tags</div>';
      if (r.default) refEl.placeholder = `the default branch (${r.default})`;
      // Placed as it opened (one line tall): it grows only as far as the window has room.
      list.style.maxHeight = `${Math.max(120, Math.min(340, window.innerHeight - list.getBoundingClientRect().top - 12))}px`;
    };
    if (refsSeen.has(url)) { fill(refsSeen.get(url)); return; }
    list.innerHTML = '<div class="muted strefnote">Asking the repository…</div>';
    try {
      const r = await api(`/git/refs?url=${encodeURIComponent(url)}`, { where: "", quiet: true });
      refsSeen.set(url, r);
      if (startGitOf(inEl.value).git === url) fill(r);
    } catch (e) { list.innerHTML = `<div class="bad strefnote">${esc(e.message || "it didn't answer")}</div>`; }
  };
  kindEl.addEventListener("change", () => { startState.kind = kindEl.value; startState.kindSet = !!kindEl.value; draw(); });
  refEl.addEventListener("input", () => drawFoot());
  const page = $main.querySelector(".startpage");
  page.addEventListener("click", async (ev) => {
    const t = ev.target;
    if (startState.kind === "apk" && apkEvent(ev, apkRedraw)) return;
    const step = t.closest("[data-sttab]");
    if (step) { keepOpts(); showStep(step.dataset.sttab); return; }
    // The ref's list: filled as it opens (the menu opens itself); a ref picked from it.
    const rb = t.closest("[data-strefs]");
    if (rb) { if (!rb.parentElement.classList.contains("open")) showRefs(); return; }
    const pick = t.closest("[data-stref]");
    if (pick) { refEl.value = pick.dataset.stref; pick.closest(".menu").classList.remove("open"); drawFoot(); refEl.focus(); return; }
    const act = t.closest("[data-stact]");
    if (act) { keepOpts(); startState.action = act.dataset.stact; draw(); return; }
    const un = t.closest("[data-unpick]");
    if (un) { P.picksTouched = true; startState.picks.splice(Number(un.dataset.unpick), 1); drawWhere(); drawFoot(); return; }
    const sg = t.closest("[data-sgpick]");
    if (sg) {
      P.picksTouched = true;
      const p = JSON.parse(sg.dataset.sgpick), i = startState.picks.findIndex((q) => pickKey(q) === pickKey(p));
      if (i >= 0) startState.picks.splice(i, 1); else startState.picks.push(p);
      drawWhere(); drawFoot(); return;
    }
    if (t.closest("#mk-add") && startState.makePick) {
      const p = startState.makePick;
      // One that's there already and built, without anything to make: as a plain pick.
      const L = startData.lab.find((x) => x.w === p.where);
      const have = p.make && (L?.vms || []).find((v) => v.guest === p.machine && v.image && v.catalog === p.make.blueprint);
      const q = have ? { where: p.where, kind: "vm", machine: p.machine, env: p.env } : p;
      if (!startState.picks.some((x) => pickKey(x) === pickKey(q))) startState.picks.push(q);
      P.picksTouched = true;
      drawWhere(); drawFoot(); return;
    }
    if (t.closest("[data-ststart]")) { await go(); return; }
    if (t.closest("[data-stsave]")) { await saveRecipe(); return; }
    if (t.closest("[data-stcopy]") || t.closest("[data-nrcopy]")) {
      try { await navigator.clipboard.writeText(runCommandLine(runValues())); toast("copied"); } catch (_) { toast("select it and copy it", true); }
      return;
    }
    if (t.closest("[data-stfilecopy]")) {
      try { await navigator.clipboard.writeText(document.querySelector("#st-opts .nr-fileta")?.value || ""); toast("copied"); } catch (_) { toast("select it and copy it", true); }
      return;
    }
    // The plan: look, tick (a change event), open a row, add or remove rows and steps.
    if (t.closest("[data-plook]")) { await lookAtProject(); return; }
    const tbo = t.closest("[data-tbopt]");
    if (tbo) { tbChoose(tbOpts[Number(tbo.dataset.tbopt)]); return; }
    if (t.closest("[data-tbback]")) { tbBack(); return; }
    if (t.closest("[data-tbadd]")) { tbCommit(); return; }
    if (t.closest("[data-tbcancel]")) { tbReset(); drawTb(false); return; }
    if (t.closest("[data-tbopen]")) { if (!TB().open) tbOpen(); else document.getElementById("st-tbin")?.focus(); return; }
    if (t.closest("[data-stother]")) { startState.otherOpen = !startState.otherOpen; drawWhere(); fitList(); return; }
    if (t.closest("[data-stmakeos]")) {
      Object.assign(startState, { tab: "make", otherOpen: true }); drawWhere(); fitList();
      document.querySelector("#st-where .acard:last-child")?.scrollIntoView({ behavior: "smooth", block: "start" }); return;
    }
    const po = t.closest("[data-plopen]");
    if (po) { const r = P.rows[Number(po.dataset.plopen)]; r.open = !r.open; drawPlan(); return; }
    if (t.closest("[data-pladd]")) { P.own += 1; P.rows.push(ownRow(P.own)); drawPlan(); applyPlan(); document.querySelector(`[data-plrun="${P.rows.length - 1}:0"]`)?.focus(); return; }
    const pq = t.closest("[data-plquick]");
    if (pq) {
      const [k, cmd] = QUICK.find(([x]) => x === pq.dataset.plquick);
      P.own += 1; P.rows.push({ ...ownRow(P.own, cmd, k), title: k });
      drawPlan(); applyPlan(); return;
    }
    const prm = t.closest("[data-plrm]");
    if (prm) { P.rows.splice(Number(prm.dataset.plrm), 1); drawPlan(); applyPlan(); return; }
    const part = t.closest("[data-plpart]");
    if (part) {
      const [i, k] = part.dataset.plpart.split(":").map(Number), row = P.rows[i], pt = rowParts(row)[k];
      pt.steps.forEach((st) => { if (pt.on) st.off = true; else delete st.off; });
      row.ticked = rowParts(row).some((x) => x.on);
      drawPlan(); applyPlan(); return;
    }
    const tri = t.closest("[data-pltry]");
    if (tri && !tri.disabled) {
      const row = P.rows[Number(tri.dataset.pltry)];
      row.tryOff = tryState(row) === "on";
      if (!row.tryOff) row.ticked = true;
      drawPlan(); applyPlan(); return;
    }
    const psa = t.closest("[data-plstepadd]");
    if (psa) { const r = P.rows[Number(psa.dataset.plstepadd)]; r.steps.push({ name: `step ${r.steps.length + 1}`, run: "" }); r.ticked = true; drawPlan(); applyPlan(); return; }
    const psr = t.closest("[data-plsteprm]");
    if (psr) {
      const { row } = planAt(psr.dataset.plsteprm);
      row.steps.splice(Number(psr.dataset.plsteprm.split(":")[1]), 1);
      if (!row.steps.length) P.rows.splice(P.rows.indexOf(row), 1);
      drawPlan(); applyPlan(); return;
    }
    // Review's change: that step, or that section of the details.
    const to = t.closest("[data-sumto]");
    if (to) {
      const k = to.dataset.sumto;
      if (k.startsWith("opt:")) showOptSec(k.slice(4)); else showStep(k);
      return;
    }
    const sec = t.closest("[data-stoptsec]");
    if (sec) { showOptSec(sec.dataset.stoptsec); return; }
    const os = t.closest("[data-stos]");
    if (os) { const [g, k] = os.dataset.stos.split(":"); showOs(g, k); return; }
    if (t.closest("[data-usesteps]")) {
      editSteps((o) => {
        const per = [["linux", o.command_linux], ["macos", o.command_macos], ["windows", o.command_windows]].filter(([, c]) => String(c || "").trim());
        o.steps = [...(String(o.command || "").trim() ? [{ name: "build", run: o.command, ...(per.length ? { os: ["linux", "macos", "windows"].filter((k) => !per.some(([x]) => x === k)) } : {}) }] : []),
          ...per.map(([k, c]) => ({ name: `build-${k}`, run: c, os: k }))];
        if (!o.steps.length) o.steps = [{ name: "build", run: "" }];
        o.steps.forEach((x) => { if (Array.isArray(x.os) && x.os.length === 1) x.os = x.os[0]; });
        o.command = o.command_linux = o.command_macos = o.command_windows = "";
      });
      return;
    }
    if (t.closest("[data-onecmd]")) {
      editSteps((o) => {
        const st = (o.steps || [])[0];
        if (st && !st.script) { if (st.os === "windows") o.command_windows = st.run; else if (st.os && !Array.isArray(st.os)) o[`command_${st.os}`] = st.run; else o.command = st.run; }
        o.steps = [];
      });
      return;
    }
    if (t.closest("[data-stepadd]")) { editSteps((o) => o.steps.push({ name: o.steps.length ? `step ${o.steps.length + 1}` : "build", run: "" })); return; }
    const mv = t.closest("[data-stepmv]");
    if (mv) {
      const [i, d] = mv.dataset.stepmv.split(":").map(Number);
      editSteps((o) => { const j = i + d; if (j >= 0 && j < o.steps.length) [o.steps[i], o.steps[j]] = [o.steps[j], o.steps[i]]; });
      return;
    }
    const del = t.closest("[data-stepdel]");
    if (del) { editSteps((o) => o.steps.splice(Number(del.dataset.stepdel), 1)); return; }
    const fl = t.closest("[data-stfile]");
    if (fl) { await openFile(fl.dataset.stfile); return; }
    if (t.closest("[data-stfileadd]")) {
      const r = await dialog("A file of the pack", field("Its path in the pack", '<input name="path" required pattern="[A-Za-z0-9_.][A-Za-z0-9_./-]*" placeholder="build-windows.ps1" autocomplete="off">',
        "a step runs it with <code>script = \"build-windows.ps1\"</code>; <code>src:</code> in front names the repository's"), { submit: "Next" });
      if (r?.path && !r.path.includes("..")) { await openFile(r.path.replace(/^\/+/, ""), true); drawOpts(); drawFoot(); }
      return;
    }
    if (t.closest("[data-stback]")) { startState.busy = null; page.classList.remove("stbusy"); drawFoot(); }
  });
  page.addEventListener("change", (ev) => {
    const t = ev.target;
    if (apkEvent(ev, apkRedraw)) return;
    if (t.dataset.pick) {
      startState.plan.picksTouched = true;
      const p = JSON.parse(t.dataset.pick), k = pickKey(p);
      startState.picks = startState.picks.filter((x) => pickKey(x) !== k);
      if (t.checked) startState.picks.push(p);
      drawWhere(); drawFoot(); return;
    }
    if (t.dataset.envfor && t.value) {
      const [kind, rest] = [t.dataset.envfor.split(":")[0], t.dataset.envfor.slice(t.dataset.envfor.indexOf(":") + 1)];
      const w = rest.slice(0, rest.lastIndexOf("/")), name = rest.slice(rest.lastIndexOf("/") + 1);
      if (t.value === "+combine") {
        t.value = "";
        combineDialog(placeTarget(w, kind, name)).then((env) => {
          if (!env) return;
          (startState.extraEnv[t.dataset.envfor] ||= []).push(env);
          const p = { where: w, kind, machine: name, env };
          if (!startState.picks.some((x) => pickKey(x) === pickKey(p))) startState.picks.push(p);
          drawWhere(); drawFoot();
        }).catch((e) => toast(e.message, true));
        return;
      }
      (startState.extraEnv[t.dataset.envfor] ||= []).push(t.value);
      const p = { where: w, kind, machine: name, env: t.value };
      if (!startState.picks.some((x) => pickKey(x) === pickKey(p))) startState.picks.push(p);
      drawWhere(); drawFoot(); return;
    }
    if (t.name === "st-tab") { startState.tab = t.value; drawWhere(); return; }
    const mk = startState.make;
    if (mk && t.name === "mk-kind") { mk.kind = t.value; drawWhere(); return; }
    if (mk && t.id === "mk-env" && t.value === "+combine") {
      t.value = mk.env;
      combineDialog("").then((env) => { if (env) { mk.env = env; drawWhere(); } }).catch((e) => toast(e.message, true));
      return;
    }
    if (mk && ["mk-where", "mk-bp", "mk-desk", "mk-env", "mk-target"].includes(t.id)) {
      const k = { "mk-where": "where", "mk-bp": "blueprint", "mk-desk": "desktop", "mk-env": "env", "mk-target": "target" }[t.id];
      mk[k] = t.value;
      if (k === "where") { drawWhere(); return; }
      if (mk.kind === "docker") startState.makePick = { where: mk.where, kind: "docker", machine: mk.target, env: mk.env };
      makeSync(); return;
    }
    if (t.closest("#st-opts")) { keepOpts(); drawFoot(); }
  });
  page.addEventListener("click", (ev) => { if (ev.target.closest("[data-stspec]")) addSpec(); });
  page.addEventListener("keydown", (ev) => { if (ev.target.id === "st-spec" && ev.key === "Enter") { ev.preventDefault(); addSpec(); } });
  // The tag builder's keys: arrows through the menu, Enter picks (or adds a name typed whole),
  // Backspace in the empty field goes back, Escape closes.
  page.addEventListener("keydown", (ev) => {
    if (ev.target.id !== "st-tbin") return;
    const T = TB();
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const n = tbOpts.length;
      if (n) { T.hi = T.hi < 0 ? (ev.key === "ArrowDown" ? 0 : n - 1) : (T.hi + (ev.key === "ArrowDown" ? 1 : n - 1)) % n; tbMenuOnly(); document.querySelector(".tbopt.hi")?.scrollIntoView({ block: "nearest" }); }
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      const o = tbOpts[T.hi];
      if (T.text.trim() && (!o || /[@:/]/.test(T.text))) tbTyped();
      else if (!o && tbStep() === "env") tbCommit();
      else tbChoose(o);
    } else if (ev.key === "Backspace" && !ev.target.value) { ev.preventDefault(); tbBack(); }
    else if (ev.key === "Escape") { tbReset(); drawTb(false); ev.target.blur(); }
  });
  // Focused (clicked, or tabbed to): open, the field kept as it is (it has the focus).
  page.addEventListener("focusin", (ev) => {
    if (ev.target.id !== "st-tbin" || TB().open) return;
    const T = TB();
    T.open = true;
    if (!tbMulti()) T.w = startData.lab[0]?.w ?? "";
    ev.target.placeholder = `${{ node: "computer", machine: "machine", env: "environment" }[tbStep()]}…`;
    ev.target.closest(".tbtag")?.classList.add("open");
    tbMenuOnly();
  });
  page.addEventListener("input", (ev) => {
    if (ev.target.id !== "st-tbin") return;
    const T = TB();
    Object.assign(T, { text: ev.target.value, hi: ev.target.value && tbStep() === "env" ? 0 : tbStep() === "env" ? -1 : 0, why: "" });
    ev.target.size = Math.max(10, T.text.length + 1);
    tbMenuOnly();
  });
  // Outside the builder: it closes (what it had is let go). Inside its menu: the field keeps the focus.
  const tbDown = (ev) => {
    if (ev.target.closest?.(".tbmenu")) { ev.preventDefault(); return; }
    if (TB().open && !ev.target.closest?.("#st-tb")) { tbReset(); drawTb(false); }
  };
  document.addEventListener("mousedown", tbDown);
  state.cleanup.push(() => document.removeEventListener("mousedown", tbDown));
  page.addEventListener("input", (ev) => {
    if (ev.target.id === "st-spec") { startState.specText = ev.target.value; const w = document.getElementById("st-specwhy"); if (w) w.textContent = ""; }
  });
  page.addEventListener("input", (ev) => { if (ev.target.closest("#st-opts")) { keepOpts(); showCmd(); showFile(); } if (ev.target.name === "st-save") showFile(); });
  // A code editor's typing isn't an input event: its keys say it (its text is in its field by then).
  for (const e of ["input", "change", "keyup", "paste", "cut"]) page.addEventListener(e, (ev) => { if (ev.target.closest?.("#st-opts")) optSumsSoon(); });
  // What PUT /recipes/<name> is sent: the form's run (or a manual start), and a pack's files.
  const packText = {};               // a built-in pack's file, fetched once (copied under a new name)
  const recipeBody = async (name) => {
    const body = startState.action === "build" ? { ...runValues(), description: data.from.description || "" }
      : { ...startRequest(inEl.value, refEl.value), on: startState.picks.map(pickSpec), show: startState.opts.show || "" };
    if (startState.action === "build" && packFiles().length) {
      // Saved under another name (an example, or a copy): the pack's files go with it.
      const files = { ...startState.files };
      if (name !== data.from.recipe || !data.from.editable) {
        const src = mode === "example" ? `example:${arg}` : data.from.recipe;
        for (const f of data.from.files || []) {
          if (f in files) continue;
          if (!(f in packText)) {
            const got = await api(`/recipes/${encodeURIComponent(src)}/files/${f.split("/").map(encodeURIComponent).join("/")}`, { where: "" }).catch(() => null);
            packText[f] = got && !got.binary ? got.text : null;
          }
          if (packText[f] != null) files[f] = packText[f];
        }
      }
      if (Object.keys(files).length) body.files = files;
    }
    return body;
  };
  // As a file: what Save recipe would write (wjtestd says, writing nothing), under the name typed.
  let fileLater = 0, fileSeq = 0;
  const showFile = () => {
    const pane = document.querySelector('#st-opts [data-stoptpane="file"]');
    if (!pane || pane.hidden) return;
    clearTimeout(fileLater);
    fileLater = setTimeout(async () => {
      const typed = (document.querySelector("input[name=st-save]")?.value || "").trim();
      const ok = /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(typed), name = ok ? typed : "NAME";
      const seq = ++fileSeq, pathEl = pane.querySelector(".stfilepath"), moreEl = pane.querySelector(".stfilemore");
      let r;
      try { r = await api(`/recipes/${encodeURIComponent(name)}/preview`, { method: "POST", body: await recipeBody(name), where: "", quiet: true }); }
      catch (e) { if (seq === fileSeq) { pathEl.textContent = `Not saved as it is: ${e.message}`; setCode(pane.querySelector(".nr-fileta"), ""); moreEl.textContent = ""; } return; }
      if (seq !== fileSeq || !pane.isConnected) return;
      pathEl.innerHTML = `<code>${esc(r.file)}</code> · ${r.exists ? "<strong>replaces the file there</strong>" : "a new file"}${ok ? "" : " · NAME: the recipe's name, typed beside Save recipe"}`;
      setCode(pane.querySelector(".nr-fileta"), r.text);
      moreEl.innerHTML = [r.files.length ? `Beside it, in <code>${esc(r.pack)}</code>: ${r.files.map((f) => `<code>${esc(f)}</code>`).join(", ")}` : "",
        r.deletes.length ? `Removed: ${r.deletes.map((f) => `<code>${esc(f)}</code>`).join(", ")}` : ""].filter(Boolean).join("<br>");
      const sum = document.querySelector('#st-opts [data-sum="file"]');
      if (sum) sum.textContent = r.file.split("/").slice(r.pack ? -2 : -1).join("/");
    }, 300);
  };
  // A recipe: a run's form, or a manual start; the machines available (made ones aren't, yet).
  const saveRecipe = async (quiet = false) => {
    keepOpts();
    const name = (document.querySelector("input[name=st-save]")?.value || "").trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(name)) { msg("a recipe name: letters, digits, . _ -"); return; }
    if (startState.seq) { msg(`a sequence: change it in its file (${startState.seq.from || "its recipe"})`); return; }
    if (startState.picks.some((p) => p.make)) { msg("a recipe names machines there are: make it first (start once), then save"); return; }
    const body = await recipeBody(name);
    try {
      await api(`/recipes/${encodeURIComponent(name)}`, { method: "PUT", body, where: "" });
      startState.files = {};
      if (quiet) return true;
      toast(`recipe ${name} saved`);
      location.hash = link(`start/recipe/${encodeURIComponent(name)}`);
    } catch (e) { msg(e.message); }
    return false;
  };
  // A file from here (the browser's computer): uploaded to wjtestd, which copies it in.
  const upload = async (file) => {
    if (!file) return;
    upEl.innerHTML = `<span class="pbar"><span style="width:0%"></span></span> uploading ${esc(file.name)}…`;
    try {
      const r = await uploadFile(file, (pct) => { const b = upEl.querySelector(".pbar span"); if (b) b.style.width = `${pct}%`; });
      startState.upload = r;
      startState.file = file;            // sent again to another computer, if it starts there
      inEl.value = r.name;
      Object.assign(startState, { kind: fileKind(r.name), kindSet: true });
      upEl.innerHTML = `<span class="badge ok">uploaded</span> ${esc(r.name)} <span class="muted">(${sizeTxt(r.bytes)}; kept 24 hours)</span>`;
      draw();
    } catch (e) { upEl.innerHTML = `<span class="badge bad">upload failed</span> ${esc(e.message)}`; }
  };
  document.getElementById("st-file").addEventListener("change", (ev) => upload(ev.target.files[0]));
  const box = document.getElementById("st-box");
  box.addEventListener("dragover", (ev) => { ev.preventDefault(); box.classList.add("dropping"); });
  box.addEventListener("dragleave", () => box.classList.remove("dropping"));
  box.addEventListener("drop", (ev) => { ev.preventDefault(); box.classList.remove("dropping"); upload(ev.dataTransfer.files[0]); });
  draw();
  if (P.rows.length) applyPlan();         // an opened recipe's run: its steps, as the plan has them
  showStep(startState.step);
  document.body.classList.toggle("actpicked", picked);
  if (!input) inEl.focus();
  // The sidebar kept current; the page isn't touched.
  state.refresh = async () => { try { await actLoad(true); } catch (_) { return; } await startSide(sel); };
}
// Start's steps, its tabs: [number, title].
const STEP_LABEL = { source: "Source", plan: "Plan", where: "Machines", review: "Review" };
// What to do's buttons: each action's icon (the sidebar's).
const START_SICO = { apkopen: "install", apkcheck: "check", build: "build", terminal: "terminal", browser: "browser", install: "install", run: "install", check: "check", copy: "copy", openfile: "copy", map: "map" };

// A staged start's error, escaped, each "job j-… [on <node>]" in it a link to that job's log
// (Activity's page of it, on its computer); a licence it names, its Review licence… button.
const stagedErrHtml = (text) => esc(text || "").replace(/\bjob (j-[0-9a-f]+)( on ([\w.-]+))?/g,
  (m, id, on, w) => `<a href="${whereLink(w || "", `job/${encodeURIComponent(id)}`)}" title="Its log, in Activity">job ${id}</a>${on || ""}`)
  + (licenceBtns(text) ? ` ${licenceBtns(text)}` : "");
// A staged start as it goes: each pick, what it's doing (its job's progress), then done.
function stagedHtml(rec, progs) {
  const st = { waiting: ["waiting", ""], working: ["working", "run"], ready: ["ready", "ok"], failed: ["failed", "bad"] };
  const rows = rec.picks.map((p, i) => {
    const [label, cls] = st[p.state] || [p.state, ""];
    const j = progs[i];
    const prog = j && (j.line || j.progress != null) ? progHtml({ progress: j.progress ?? (/(\d{1,3})%/.exec(j.line || "") ? Number(/(\d{1,3})%/.exec(j.line)[1]) : null),
      status: String(j.line || "").replace(/^==> /, "") }) : "";
    const jl = p.job ? ` <a href="${whereLink(p.job_where || "", `job/${encodeURIComponent(p.job)}`)}">its log</a>` : "";
    return `<div class="stprow">${badge(label, cls)}<div class="stpwhat"><strong>${esc(p.label)}</strong>
      <div class="muted asmall">${p.state === "failed" ? `<span class="bad">${stagedErrHtml(p.error)}</span>` : esc([p.note, p.state === "working" ? p.step : ""].filter(Boolean).join(" · "))}${jl}</div>${p.state === "working" ? prog : ""}</div></div>`;
  }).join("");
  const head = { preparing: "Getting it ready", starting: "Starting", started: "Started", failed: "It didn't start" }[rec.state] || rec.state;
  return `<section class="acard stprog"><header class="ahead"><span class="anum">${rec.state === "failed" ? "!" : "→"}</span>
      <div class="atitle"><h2>${esc(head)}</h2><p>${rec.state === "failed" ? stagedErrHtml(rec.error) : "Made and built first where it has to be; it starts once each is ready. This page can be closed: it carries on, and what starts is in Running."}</p></div>
      ${rec.state === "failed" ? `<div class="aside">${btn("Change it", { stback: "1" })}</div>` : ""}</header>${rows}</section>`;
}
// The handover a started VM's page opens with (what to show, its folder): kept for that page.
function startHandoff(r, show, where) {
  const term = ["terminal", "copy", "map"].includes(r.plan?.action);
  const sh = show || (term ? "terminal" : "screen");
  for (const l of r.leases || []) {
    try { sessionStorage.setItem(handoffKey(l.ref, apiBase(where)), JSON.stringify({ show: sh, dir: r.plan.cwd || r.plan.dir || "", at: Date.now() })); } catch (_) { /* no storage */ }
  }
  for (const c of r.containers || []) {
    try { sessionStorage.setItem(handoffKey(`container:${c.name}`, apiBase(where)), JSON.stringify({ show: "terminal", dir: c.dir, job: c.job, at: Date.now() })); } catch (_) { /* no storage */ }
  }
}

// The request for what's in the input (POST /start, PUT /recipes): its source and action.
function startRequest(text, refText) {
  const action = startState.action;
  const x = text.trim();
  if (action === "terminal") { const g = startGitOf(x); return { action, git: g.git, ref: refText.trim() || g.ref }; }
  if (action === "browser") return { action, url: x };
  const src = startState.upload ? { upload: startState.upload.id } : /^https?:\/\//i.test(x) ? { url: x } : { path: x };
  return { action, ...src, ...(action === "map" ? { writable: !!startState.opts?.writable } : {}) };
}

// The upload (POST /uploads) to a computer (this one by default), with its progress: {id, name, bytes}.
const uploadFile = (file, progress, where = "") => uploadTo(apiBase(where), file, progress);

// What the input names, for the machines that can take it: {name, os, isDir}.
export function startTarget(text) {
  const name = (startState.upload?.name || text.trim().split(/[?#]/)[0].replace(/[/\\]+$/, "").split(/[/\\]/).pop() || "");
  const ext = (name.match(/\.([A-Za-z0-9]+)$/) || [])[1]?.toLowerCase() || "";
  return { name, os: INSTALLER_OS[ext] || "", isDir: startState.kind === "folder" };
}
// Why a machine can't take it ("" when it can): launch.fits, here.
export function startFits(action, t, v) {
  if (t.os && ["install", "check", "run"].includes(action) && v.os !== t.os) return `for ${t.os}`;
  if (action === "run" && v.os === "windows" && /\.(tar(\.\w+)?|tgz|tbz2?|txz|tzst)$/i.test(t.name)) return "a tar archive: Windows takes a .zip";
  if (action === "check" && !CHECKABLE_RE.test(t.name)) return "needs someone at the screen";
  if (action === "terminal" && v.os === "windows") return "Windows: not yet";
  if (action === "map" && v.os !== "linux") return "Linux only";
  if (action === "copy" && t.isDir && v.os === "windows") return "a folder into Windows: not yet";
  if (["browser", "install", "openfile", "check", "run"].includes(action) && v.desktop === "console") return "no desktop";
  return "";
}
export const CONTAINER_OK = ["terminal", "copy", "map"];
// A pick's kind, beside its name: VM or Docker (a container target).
export const pickTag = (p) => (p.kind === "docker" ? kindTag("container", "docker") : kindTag("vm", "vm"));

// POST /start on a computer, and the handovers kept for the pages that open: {plan, leases, containers}.
export async function startNow(req, show = "", where = state.where) {
  const r = await api("/start", { method: "POST", body: req, where });
  const term = ["terminal", "copy", "map"].includes(req.action);
  const sh = show || (term ? "terminal" : "screen");
  for (const l of r.leases) {
    try { sessionStorage.setItem(handoffKey(l.ref, apiBase(where)), JSON.stringify({ show: sh, dir: r.plan.cwd || r.plan.dir || "", at: Date.now() })); } catch (_) { /* no storage */ }
  }
  for (const c of r.containers || []) {
    try { sessionStorage.setItem(handoffKey(`container:${c.name}`, apiBase(where)), JSON.stringify({ show: "terminal", dir: c.dir, job: c.job, at: Date.now() })); } catch (_) { /* no storage */ }
  }
  return r;
}
// After the starts: the first machine's page (on its computer); the others in Live.
export function startGo(done, action) {
  const n = done.reduce((s, { r }) => s + r.leases.length + (r.containers || []).length, 0);
  if (action === "check") {
    toast(`checking ${done[0]?.r.plan.name} on ${n} machine${n === 1 ? "" : "s"}: the runs show in Live, each with its report`);
    location.hash = whereLink(done.length > 1 ? "" : done[0].w, "jobs/live");
    return;
  }
  const first = done.find(({ r }) => r.leases.length || r.containers?.length);
  if (!first) return;
  const { w, r } = first;
  if (r.leases.length) {
    const l = r.leases[0];
    toast(`${w ? `${w}: ` : ""}${l.ref}: ${l.state === "queued" ? `waiting for memory (#${l.position})` : "starting"}${n > 1 ? `; ${n - 1} more in Running` : ""}`);
    location.hash = machinePage(l.ref, w);
  } else {
    toast(`${r.containers[0].name} started${n > 1 ? `; ${n - 1} more in Running` : ""}`);
    location.hash = machinePage(`container:${r.containers[0].name}`, w);
  }
}
export const handoffKey = (ref, base = state.base) => `wjtest.handoff:${base}:${ref}`;

// `wjtest run`'s options table (run/options.py, GET /run-options): the form's options of it
// become the command line's flags from there, so a new option needs no change here.
let runOptions = null;
function tableFlags(x, a) {
  for (const o of runOptions.filter((o) => o.form && o.name !== "save")) {
    const v = x[o.name];
    if (v === undefined || v === null || v === "" || v === false) continue;
    if (o.kind === "flag" || (o.kind === "keep" && v === true)) a.push(o.flag);
    else if (o.kind === "list") listOf(v).forEach((g) => a.push(o.flag, g));
    else a.push(o.flag, String(v));
  }
}

// The same run as a `wjtest run` command line (for a terminal: a directory's, or a copy).
function runCommandLine(x) {
  const a = ["wjtest", "run"];
  if (x.on.length) a.push("--on", x.on.join(","));
  if (x.git) a.push("--git", x.git + (x.ref ? `#${x.ref}` : ""));
  if (x.source) a.push("--src", x.source);
  // Per family (apt=a,b brew=c): a recipe's table, in --recipe-json below.
  const fam = x.packages && /(^|\s)[a-z]+=/.test(x.packages)
    ? Object.fromEntries([...x.packages.trim().matchAll(/([a-z]+)=([^=]*?)(?=\s+[a-z]+=|$)/g)].map(([, f, n]) => [f, listOf(n.replace(/\s+/g, ","))]))
    : null;
  if (x.packages && !fam) a.push("--packages", listOf(x.packages.replace(/\s+/g, ",")).join(","));
  listOf(x.env.replace(/\n/g, ",")).forEach((e) => a.push("--env", e));
  if (runOptions) tableFlags(x, a);
  else {                                   // the table not here yet (an old daemon): the form's own
    if (x.setup) a.push("--setup", x.setup);
    listOf(x.artifacts).forEach((g) => a.push("--artifacts", g));
    if (x.after) a.push("--after", x.after);
    if (x.timeout) a.push("--timeout", x.timeout);
    if (x.keep_failed) a.push("--keep-failed");
  }
  if (x.setup_windows) a.push("--windows-setup", x.setup_windows);
  if (x.command_windows) a.push("--windows-command", x.command_windows);
  if (x.toolsets?.length) a.push("--toolsets", x.toolsets.join(","));
  const extra = cliExtras({ ...(fam ? { packages: fam } : {}), on_os: x.on_os, steps: x.steps, params: x.params, install: x.install, try: x.try, stages: x.stages, package: x.package,
    dir: x.dir, needs: x.needs, lfs: x.lfs, ...(x.submodules === false ? { submodules: false } : {}) });
  if (extra) a.push("--recipe-json", extra);
  if (x.save) a.push("--save", x.save);
  if (x.command) a.push("--", x.command);
  // An option to a line (continued with \), so it reads, and copies, as one command; a note
  // above it (a # in it would end it).
  const notes = a.filter((w) => w.startsWith("#")), words = a.filter((w) => !w.startsWith("#"));
  return notes.map((n) => `${n}\n`).join("") + words.map((w, i) => (i < 2 || w.startsWith("--") ? w : shq(w)))
    .reduce((s, w, i) => (i ? `${s}${i > 1 && w.startsWith("--") ? " \\\n  " : " "}${w}` : w), "");
}

// The engine's other containers (not wjtest's): shown, collapsed until opened. Their logs,
// started, stopped and restarted (stopping by a long press); never removed from here.
// The registries this engine is logged in to: which, and how, never a secret; logging in
// stays the user's own, in a terminal.
export function registriesPanel(list, page = true) {
  if (!list) return '<div class="panel empty">No container engine to ask.</div>';
  const rows = list.filter((x) => x.registry !== "*").map((x) => `<tr><td class="mono">${esc(x.registry)}</td>
    <td class="muted">${esc(x.how)}</td><td class="muted mono" title="${esc(x.file)}">${esc(x.file.replace(/^.*\/(\.docker|containers)\//, "~/$1/"))}</td></tr>`).join("");
  const helper = list.find((x) => x.registry === "*");
  return `<details class="others panel"${page ? " open" : ""}><summary><strong>Registries</strong>
      <span class="muted">${rows ? `logged in to ${list.filter((x) => x.registry !== "*").length}` : "no logins"}${helper ? ` · ${esc(helper.how)}` : ""}</span>
      ${infoTip(`<p>Images are pulled with this engine's own logins: wjtest never stores a registry's credentials.
      Public images need none. For a private one, log in in a terminal: <code>docker login &lt;registry&gt;</code>
      (ECR: <code>aws ecr get-login-password … | docker login …</code>; ghcr.io: a token with <code>read:packages</code>).</p>`)}</summary>
    ${rows ? `<table class="otable ctable"><thead><tr><th>Registry</th><th>How</th><th>Where</th></tr></thead><tbody>${rows}</tbody></table>` : ""}</details>`;
}

export function otherContainers(list, page = false) {
  let open = page;
  try { open ||= localStorage.getItem("wjtest.othersOpen") === "1"; } catch (_) { /* private mode */ }
  const running = list.filter((x) => x.state === "running").length;
  // Each image, then the containers made from it (several from one: Compose services).
  const byImage = new Map();
  for (const x of list) { if (!byImage.has(x.image)) byImage.set(x.image, []); byImage.get(x.image).push(x); }
  const rows = [...byImage.entries()].map(([image, cs]) => {
    const n = cs.length, on = cs.filter((x) => x.state === "running").length;
    const head = `<tr class="oimage"><td>${kindTag("layer", "image")} ${imageLink(image, `<span class="mono" title="${esc(image)}">${esc(image.length > 48 ? `${image.slice(0, 46)}…` : image)}</span>`)}</td>
      <td class="muted">${n} container${n === 1 ? "" : "s"}${on ? ` · ${on} running` : ""}</td><td></td><td class="acts"><div class="row">${startImageBtn(image, false)}${menu([imageDetailBtn(image)])}</div></td></tr>`;
    return head + cs.map((x, k) => {
      const up = x.state === "running", paused = x.state === "paused";
      const items = [btn("Watch", { href: link(`running/container/${encodeURIComponent(x.name)}`) }), `<button data-ologs="${esc(x.name)}">Logs</button>`,
        up ? `<button data-oact="pause" data-name="${esc(x.name)}" title="Freeze its processes: Resume carries on">Pause</button>` : "",
        up && x.python ? `<button data-cbrowse="other" data-container="${esc(x.name)}">Browse files</button>` : "",
        up ? `<button data-oact="restart" data-name="${esc(x.name)}">Restart</button>` : ""];
      const ports = x.ports ? [...new Set(x.ports.split(", ").map((p) => p.replace(/^\[::\]:|^0\.0\.0\.0:/, "")))].join(", ") : "";
      return `<tr class="sub d1"><td><span class="ctree">${k === n - 1 ? "└" : "├"}</span>
          ${kindTag("container", "container")} ${containerLink(x.name, `<strong>${esc(x.name)}</strong>`)}${x.project ? ` <span class="muted" title="Compose project ${esc(x.project)}${x.service ? `, service ${esc(x.service)}` : ""}">· ${esc(x.project)}</span>` : ""}</td>
        <td>${paused ? badge("paused", "run") : up ? badge("running", "live") : badge(x.state || "stopped", "")} <span class="muted">${esc(x.status || "")}</span></td>
        <td class="mono muted" title="${esc(ports)}">${esc(ports)}</td>
        <td class="acts"><div class="row">${paused ? btn("Resume", { oact: "unpause", name: x.name, title: "Carry on where it was paused" }) : ""}${up || paused ? holdBtn("Stop", { oact: "stop", name: x.name, confirm: `Stop ${x.name}? It isn't wjtest's: whatever runs in it stops (a restart policy or Compose may start it again).` })
          : btn("Start", { oact: "start", name: x.name, title: "Start this container again (the same one: what it wrote is still there)" })}${menu(items)}</div></td></tr>`;
    }).join("");
  }).join("");
  return `<details class="others panel"${open ? " open" : ""}><summary><strong title="Not wjtest's: shown, started and stopped here, never removed">Other images &amp; containers</strong>
      <span class="muted">${list.length ? `${list.length} · ${running} running` : "none"}</span></summary>
    ${list.length ? `<div class="scroll" style="margin-top:8px"><table class="otable ctable"><thead><tr><th>Image, container</th><th>State</th><th>Ports</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
      : '<p class="muted">No other containers.</p>'}</details>`;
}

// A container's recent output (`docker logs`), in a fixed-size window; Refresh reads it again.
export function otherLogs(name) {
  dialog(`Logs of ${name}`, `<div class="lg"><div class="lg-bar"><span class="muted" data-n>reading…</span><span class="spacer"></span>
      <label class="df-chk"><input type="checkbox" data-wrap> wrap lines</label>
      <select data-tail><option value="500">last 500 lines</option><option value="2000" selected>last 2,000</option><option value="10000">last 10,000</option></select>
      <button type="button" data-reload>Refresh</button></div><pre class="lg-out" data-out></pre></div>`,
  { submit: "", wide: true, cls: "dfdlg", onOpen: (dlg) => {
    const out = dlg.querySelector("[data-out]");
    const load = async () => {
      dlg.querySelector("[data-n]").textContent = "reading…";
      try {
        const r = await fetch(`${API}${state.base}/containers/other/${encodeURIComponent(name)}/logs?tail=${dlg.querySelector("[data-tail]").value}`, { credentials: "same-origin", headers: authHeaders() });
        const text = await r.text();
        if (!r.ok) throw new Error(text);
        out.textContent = text || "(no output)";
        const n = text ? text.split("\n").length : 0;
        dlg.querySelector("[data-n]").textContent = `${n.toLocaleString()} line${n === 1 ? "" : "s"}, newest last`;
        out.scrollTop = out.scrollHeight;
      } catch (e) { out.textContent = ""; dlg.querySelector("[data-n]").innerHTML = `<span class="badge bad">error</span> ${esc(e.message)}`; }
    };
    dlg.querySelector("[data-reload]").addEventListener("click", load);
    dlg.querySelector("[data-tail]").addEventListener("change", load);
    dlg.querySelector("[data-wrap]").addEventListener("change", (ev) => out.classList.toggle("wrap", ev.target.checked));
    load();
  } });
}

// Inside a container image (desktop or project) or a test run's running container.
export function browseContainer({ cbrowse: target, image = "", container = "", stopped = "" }) {
  const q = (path) => new URLSearchParams({ path, ...(container ? { container } : { image }) }).toString();
  const at = `/containers/${encodeURIComponent(target)}`;
  const what = target === "other" ? container : container ? `${stopped ? "the stopped" : "the running"} container ${container}` : image ? `${target}:${image}` : `the ${target} image`;
  browseFiles(`Files of ${what}`, { ls: (path) => `${at}/ls?${q(path)}`, cat: (path) => `${at}/cat?${q(path)}`, zip: (path) => `${at}/zip?${q(path)}` },
    target === "other" ? "Live, as the container has it now. Read-only here."
      : container && stopped ? "As it was when it stopped (read from a copy: the container itself isn't started). Read-only here."
        : container ? "Live: what the run has written so far (its results are in <code>/out</code>). Read-only here." : "");
}

// What a project image adds to the desktop image it was built on: files and packages.
export function containerAdded(target, image) {
  diffFrame(`What ${target}:${image} adds`, "Listing both images' files and packages (a few seconds)…", async (dlg) => {
    const box = dlg.querySelector("[data-diff]");
    try {
      const r = await api(`/containers/${encodeURIComponent(target)}/added?${new URLSearchParams({ image })}`);
      renderDiff(box, r, `Against ${r.base_note ? esc(r.base_note) : `the ${esc(target)} image it was built on`}.
        A changed file differs in type, size, time or link target; contents aren't compared.`);
    } catch (e) { box.querySelector(".df-wait").innerHTML = `<p><span class="badge bad">error</span> ${esc(e.message)}</p>`; }
  });
}

// A run as a row of the Activity page's tables.
export function runRow(j) {
  const secs = (j.ended || Date.now() / 1000) - (j.started || j.created);
  return `<tr class="runrow" data-href="${ilink(j, `run/${esc(j.id)}`)}"><td class="st">${stateCell(j)}</td>
    <td>${iwhere(j)}<a href="${ilink(j, `run/${esc(j.id)}`)}"><span class="kind k-run">run</span> <strong>${esc(j.name || "")}</strong></a> <span class="muted">on</span> ${esc(j.target || "")}
      <span class="muted">· ${runDur(secs)}${j.tests ? ` · ${testsText(j.tests)}` : j.status && ["running", "queued"].includes(j.state) ? ` · ${esc(j.status)}` : ""}</span></td>
    <td class="muted tm">${clock(j.created)}</td><td class="muted tm"><a class="muted" href="${ilink(j, `run/${esc(j.id)}`)}">${esc(j.id)}</a></td>
    <td class="acts">${stopBtn(j, { runstop: j.id, ...iw(j) })}</td></tr>`;
}
export const runDur = (s) => (s >= 3600 ? `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`
  : s >= 60 ? `${Math.floor(s / 60)}m${String(Math.floor(s % 60)).padStart(2, "0")}s` : `${Math.max(0, Math.round(s))}s`);
export const testsText = (t) => `${t.passed} passed${t.failed ? `, <span class="bad-text">${t.failed} failed</span>` : ""}${t.skipped ? `, ${t.skipped} skipped` : ""}`;

// A job's or a run's state, and its exit code when that isn't 0.
export const stateCell = (j) => `${badge(j.state)}${j.rc != null && j.rc !== 0 ? ` <span class="muted" style="font-size:12px">exit ${j.rc}</span>` : ""}`;
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

// The runs of one `wjtest run` on several targets (one set): one row, a dot per target linking
// to its run; where its first run is in the list.
function runSets(items) {
  const sets = new Map();
  for (const x of items) if (x.run && x.set) { if (!sets.has(x.set)) sets.set(x.set, []); sets.get(x.set).push(x); }
  const out = [];
  for (const x of items) {
    const rs = x.run && x.set ? sets.get(x.set) : null;
    if (!rs || rs.length < 2) out.push(x);
    else if (rs[0] === x) out.push({ runset: rs, created: Math.min(...rs.map((r) => r.created)) });
  }
  return out;
}
function runSetRow({ runset: rs, created }) {
  const st = rs.some((r) => r.state === "running") ? "running" : rs.some((r) => r.state === "queued") ? "queued"
    : rs.some((r) => r.state === "failed") ? "failed" : rs.every((r) => r.state === rs[0].state) ? rs[0].state : "done";
  const name = rs[0].name || "";
  return `<tr class="runrow" data-href="${ilink(rs[0], `run/${esc(rs[0].id)}`)}"><td class="st">${badge(st)}</td>
    <td>${iwhere(rs[0])}<a href="${ilink(rs[0], `run/${esc(rs[0].id)}`)}"><span class="kind k-run">run</span> <strong>${esc(name)}</strong></a> <span class="muted">on ${rs.length} targets</span>
      <span class="settargets">${rs.map((r) => `<a href="${ilink(r, `run/${esc(r.id)}`)}" title="${esc(r.target || r.id)}: ${esc(r.state)}${r.tests ? ` · ${r.tests.passed} passed, ${r.tests.failed} failed` : ""}"><i class="jdot ${JOB_DOT[r.state] || "off"}"></i>${esc(r.target || r.id)}</a>`).join("")}</span></td>
    <td class="muted tm">${clock(created)}</td><td class="muted tm">${esc(rs[0].set)}</td><td class="acts"></td></tr>`;
}

// A manual start (an `open` job): what it brought in, its machine's page, Start again.
function openRow(j) {
  const o = openJobInfo(j);
  return `<tr class="runrow" data-href="${ilink(j, `job/${esc(j.id)}`)}"><td class="st">${stateCell(j)}</td>
    <td>${iwhere(j)}<a href="${ilink(j, `job/${esc(j.id)}`)}"><span class="kind k-start">start</span> <strong>${esc(openLabel(o))}</strong></a>
      <span class="muted">${esc(o.what.replace(/^https?:\/\//, ""))} · on</span> <a href="${machinePage(o.ref, j.where ?? state.where)}">${esc(o.ref.replace(/^container:/, ""))}</a></td>
    <td class="muted tm">${clock(j.created)}</td><td class="muted tm"><a class="muted" href="${ilink(j, `job/${esc(j.id)}`)}">${esc(j.id)}</a></td>
    <td class="acts">${["running", "queued"].includes(j.state) ? btn("Stop", { cancel: j.id, ...iw(j) }) : btn("Start again", { href: ilink(j, `start/again/${esc(j.id)}`), title: "Start it again (or change it first)" })}</td></tr>`;
}

// A running job's machine (a VM it holds: guest/instance), watched in its Running tab.
const watchBtn = (j) => {
  const ref = (j.refs || []).find((r) => /^[^/:]+\/[^/]+$/.test(r));
  return ref ? btn("Watch", { href: machinePage(ref, j.where ?? state.where), title: `${ref} in its Running tab` }) : "";
};
export function jobsTable(jobs) {
  if (!jobs.length) return '<span class="muted">none</span>';
  return `<table class="jtable"><tbody>` +
    runSets(jobs).map((j) => j.runset ? runSetRow(j) : j.run ? runRow(j) : (j.argv || [])[0] === "open" ? openRow(j) : `<tr data-href="${ilink(j, `job/${esc(j.id)}`)}"><td class="st">${stateCell(j)}</td>
      <td>${iwhere(j)}<a href="${ilink(j, `job/${esc(j.id)}`)}"><code>${esc(j.title)}</code></a>${j.note ? ` <span class="muted">${esc(j.note)}</span>` : ""}</td>
      <td class="muted tm">${clock(j.created)}</td><td class="muted tm"><a class="muted" href="${ilink(j, `job/${esc(j.id)}`)}">${esc(j.id)}</a></td>
      <td class="acts">${j.state === "running" ? watchBtn(j) : ""}${stopBtn(j, { cancel: j.id, ...iw(j) })}</td></tr>`).join("") +
    "</tbody></table>";
}

// Jobs in groups: what one client (a terminal, a UI tab, the tray, a remote user) did in one
// sitting, for one project. A job joins its client's latest group for that project unless the
// group was quiet for JOB_GAP_S; jobs without an origin group by time alone. A job without a
// project (a run's own job, its VM's start and discard, a Try it after it: the UI's carry none)
// joins its client's latest group, whatever its project; a new group for a project takes those
// of the last JOB_LEAD_S before it (a run's own job is made just before the run).
const JOB_GAP_S = 15 * 60, JOB_LEAD_S = 60;
export function jobGroups(jobs) {
  const open = new Map();   // origin|project -> its latest group
  const latest = new Map(); // origin -> its latest group, of any project
  const groups = [];
  const seqs = new Map();   // a sequence's id -> its group: its runs together, however long they take
  const fresh = (g, j) => g && j.created - g.last <= JOB_GAP_S;
  for (const j of [...jobs].sort((a, b) => a.created - b.created)) {
    const origin = j.origin || "", project = j.project || "", key = `${origin}|${project}`;
    if (j.sequence?.id) {
      let sg = seqs.get(j.sequence.id);
      if (!sg) { sg = { origin, project, jobs: [], first: j.created, last: j.created, sequence: j.sequence }; seqs.set(j.sequence.id, sg); groups.push(sg); }
      sg.jobs.push(j);
      sg.last = Math.max(sg.last, j.ended || j.started || j.created);
      continue;
    }
    let g = project ? open.get(key) : latest.get(origin);
    if (!fresh(g, j)) {
      g = { origin, project, jobs: [], first: j.created, last: j.created };
      groups.push(g);
      const l = latest.get(origin);
      if (project && fresh(l, j) && !l.project) {
        const lead = l.jobs.filter((x) => j.created - x.created <= JOB_LEAD_S);
        if (lead.length) {
          l.jobs = l.jobs.filter((x) => !lead.includes(x));
          g.jobs.push(...lead);
          g.first = lead[0].created;
          if (!l.jobs.length) groups.splice(groups.indexOf(l), 1);
          else l.last = Math.max(...l.jobs.map((x) => x.ended || x.started || x.created));
        }
      }
    }
    if (g.project) open.set(`${origin}|${g.project}`, g);
    latest.set(origin, g);
    g.jobs.push(j);
    g.last = Math.max(g.last, j.ended || j.started || j.created);
  }
  for (const g of groups) {
    g.id = `${g.origin}|${g.jobs[0].id}`;
    // The commands typed (newest first, each once) and every instance or container touched.
    g.commands = [...new Set(g.jobs.map((j) => j.command).filter(Boolean).reverse())];
    g.refs = [...new Set(g.jobs.flatMap((j) => j.refs || []))];
  }
  return groups.sort((a, b) => b.jobs[b.jobs.length - 1].created - a.jobs[a.jobs.length - 1].created);
}

export function originLabel(o) {
  if (!o) return "Earlier";
  if (o === ORIGIN) return "Web UI, this tab";
  if (o === "tray") return "Tray";
  if (o === "daemon") return "wjtestd";
  if (o.startsWith("ui:")) return "Web UI, another tab";
  if (o === "ui") return "Web UI";
  if (o === "cli") return "Terminal";
  if (o.startsWith("cli:")) return `Terminal ${o.slice(4)}`;
  if (o.startsWith("remote:")) return `${o.split(":")[1]} (remote)`;
  return o;
}

const JOB_DOT = { done: "ok", failed: "bad", running: "warn", queued: "warn", cancelled: "off", lost: "off" };
// A group's jobs by state, one count per colour, in the colours of their rows' badges: failed
// (red), running (blue), queued or cancelled (yellow), done (green), lost (grey). Only the
// colours it has; each one it has shows.
const JOB_KINDS = [["bad", "failed", ["failed"]], ["run", "running", ["running"]],
  ["warn", "queued or cancelled", ["queued", "cancelled"]], ["ok", "done", ["done"]]];
// A sequence's group: how far it's got, in a line.
export function sequenceLine(g) {
  const of = g.sequence.of, at = (n) => g.jobs.find((j) => j.sequence?.n === n);
  for (let n = 1; n <= of; n++) {
    const j = at(n), st = j?.state || "queued";
    const t = j?.sequence?.title || `run ${n}`;
    if (st === "running") return `${n} of ${of}: ${t} running`;
    if (st === "queued") return `${n} of ${of}: ${t} waiting`;
    if (st !== "done") return `${t} ${st === "cancelled" ? "stopped" : "failed"}: ${of - n} not started`;
  }
  return `all ${of} passed`;
}
export function jobDots(jobs) {
  const known = JOB_KINDS.flatMap((k) => k[2]);
  const kinds = [...JOB_KINDS, ["off", "lost", jobs.map((j) => j.state).filter((x) => !known.includes(x))]];
  return `<span class="jdots">${kinds.map(([cls, what, states]) => {
    const n = jobs.filter((j) => states.includes(j.state)).length;
    return n ? `<span class="badge jcount ${cls}" title="${n} ${what}">${n}</span>` : "";
  }).join("")}</span>`;
}
