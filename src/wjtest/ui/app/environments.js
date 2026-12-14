// wjtest's web UI: The Environments page (this computer's [envs]). (ui/app.js loads the modules.)
import { $main, FAMILY_NAMES, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, help, holdBtn } from "./screentools.js";
import { menuSep } from "./views.js";
import { menu } from "./hardware.js";
import { envKind, envOsIcos, sico } from "./machines.js";
import { aliasCell, buildEnv, envNameFor, envRef, envState, placeName } from "./docker.js";
import { routeLeft, routeNow } from "./routing.js";
import { dialog, field } from "./workbench.js";
import { refreshSoon } from "./theme.js";
import { bpNarrow, bpResizer } from "./blueprints.js";
import { newToolPicker, PK_LIST, toolPickerHtml, TP_FAMILIES, TP_VERSION, tpAsked, tpChosen, tpExtra, tpMsys2Why, tpNeedsMsys2, tpPackages, tpTogether, tpWhy, VM_SYSTEMS, wireToolPicker } from "./toolpicker.js";

// The Environments page (this computer's [envs]), laid out as Blueprints is: the list in a
// sidebar, the one chosen on the right with its tools and the Docker images and VMs it's on (its
// aliases), whether built. Only this computer's: another's are edited there. Narrow: the list is
// the page, and the one chosen slides in over it.
const envLink = (n) => link(n ? `environments/${encodeURIComponent(n)}` : "environments");
const envPage = { leaving: false, side: "" };
const ENV_SIDE = [["builtin", "Built in"], ["custom", "Custom"]];
const envSideOf = (x) => (x.builtin ? "builtin" : "custom");
// The systems an environment's tools can go on: "Linux, Windows, macOS".
function envSystems(x, catalog) {
  const fs = TP_FAMILIES.filter((f) => !envWhyNot(x, catalog, { family: f, distro: "" })), lin = fs.filter((f) => !VM_SYSTEMS[f]);
  return [lin.length === Object.keys(FAMILY_NAMES).length ? "Linux" : lin.length ? `Linux (${lin.map((f) => FAMILY_NAMES[f] || f).join("; ")})` : "",
    ...fs.filter((f) => VM_SYSTEMS[f]).map((f) => VM_SYSTEMS[f])].filter(Boolean);
}
const envTabsHtml = (list) => ENV_SIDE.map(([k, l]) => `<button role="tab" class="${k === envPage.side ? "on" : ""}" data-envside="${k}" aria-selected="${k === envPage.side}">${sico(k === "builtin" ? "recipes" : "custom")}${l} <span class="bpn">${list.filter((x) => envSideOf(x) === k).length}</span></button>`).join("");
const envToolLabel = (catalog, id) => { const [i, ...v] = id.split("="); return (catalog.find((t) => t.id === i)?.label || i) + (v.length ? ` ${v.join("=")}` : ""); };
const envPkTxt = (p) => (Array.isArray(p) ? p : Object.entries(p).flatMap(([f, l]) => [].concat(l).map((x) => (f === "all" || f === "*" ? x : `${f}: ${x}`))));
const envTools = (x, catalog) => [].concat(x.toolsets).map((id) => envToolLabel(catalog, id)).concat(envPkTxt(x.packages));
const ENV_INFO = `<p>An environment is a list of tools and packages with a name. Put it on a Docker image, or a Linux, Windows or macOS VM (this computer's, or another computer's), and wjtest
      adds its tools there. An alias there gives it a short name to run it by; without one it's run as environment@image.</p>
      <p>The built-in ones are wjtest's, each one list for every system: it can't be put where one of its tools can't go. Copy one to customise it.</p>
      <p>When its tools change, it's out of date where it's built, and built again when it's next run.</p>`;
function envItemsHtml(list, catalog, name) {
  const items = list.filter((x) => envSideOf(x) === envPage.side);
  if (!items.length) return envPage.side === "custom" ? `<div class="muted bpnone">None yet. Make one, or copy a built-in one and change its tools.
      <div class="row" style="margin-top:10px">${btn("New environment…", { envnew: "1" })}</div></div>` : '<div class="muted bpnone">None.</div>';
  return items.map((x) => {
    const old = x.on.filter((p) => p.state === "old").length;
    return `<a class="bpitem${x.name === name ? " on" : ""}" href="${envLink(x.name)}">
      <div class="bpitemhead">${sico(...envKind(x))}<span class="mono">${esc(x.name)}</span><span class="spacer"></span>${envOsIcos(x)}${x.problem ? badge("problem", "bad") : ""}</div>
      <div class="muted bpdesc" title="${esc(envTools(x, catalog).join(", "))}">${esc(x.description || envTools(x, catalog).join(", ") || "nothing")}</div>
      <div class="bpitemmeta"><span class="muted">${x.on.length ? `on ${esc(x.on.length > 2 ? `${x.on.slice(0, 2).map((p) => placeName(p.target)).join(", ")} +${x.on.length - 2}` : x.on.map((p) => placeName(p.target)).join(", "))}` : "not on anything yet"}</span>
        ${old ? badge("out of date", "warn") : ""}</div></a>`;
  }).join("");
}
// The page's frame, kept when it's already there (its scroll, its width); returns the right side.
function envLayout(list, catalog, name) {
  let shell = $main.querySelector(":scope > .bpshell.envshell");
  const fresh = !shell;
  if (fresh) {
    $main.innerHTML = `<div class="bpshell envshell">
      <aside class="bpside">
        <div class="bpbar"><h1>Environments${help(ENV_INFO)}</h1>
          <span class="spacer"></span>${btn("New…", { envnew: "1", title: "A new environment: tools and packages, with a name" })}</div>
        <div class="bpsidetabs" role="tablist"></div>
        <div class="bpitems"></div>
      </aside>
      <div class="bpresize" role="separator" aria-orientation="vertical" aria-label="sidebar width" tabindex="0" title="Drag to resize (double-click: as it was)"></div>
      <section class="bpdetail"></section></div>`;
    shell = $main.querySelector(".bpshell");
    bpResizer(shell);
    shell.addEventListener("click", (ev) => {
      const t = ev.target.closest("[data-envside]");
      if (!t) return;
      envPage.side = t.dataset.envside;
      try { localStorage.setItem("wjtest.envSide", envPage.side); } catch (_) { /* private mode */ }
      shell.querySelector(".bpsidetabs").innerHTML = envTabsHtml(envPage.list);
      const items = shell.querySelector(".bpitems");
      items.innerHTML = envItemsHtml(envPage.list, catalog, shell.dataset.name || "");
      items.scrollTop = 0;
    });
  }
  // Opening one shows its tab; the tab chosen before, else Custom when there are any.
  const chosenX = name && list.find((x) => x.name === name);
  if (!envPage.side) { try { envPage.side = localStorage.getItem("wjtest.envSide") || ""; } catch (_) { /* private mode */ } }
  if (chosenX && (fresh || shell.dataset.name !== name)) envPage.side = envSideOf(chosenX);
  if (!ENV_SIDE.some(([k]) => k === envPage.side)) envPage.side = list.some((x) => !x.builtin) ? "custom" : "builtin";
  envPage.list = list;
  shell.dataset.name = name || "";
  shell.querySelector(".bpsidetabs").innerHTML = envTabsHtml(list);
  const chosen = !!chosenX;
  const items = shell.querySelector(".bpitems");
  items.innerHTML = envItemsHtml(list, catalog, name || "");
  if (chosen && fresh) items.querySelector(".bpitem.on")?.scrollIntoView({ block: "nearest" });
  const pane = shell.querySelector(".bpdetail");
  const was = shell.classList.contains("picked");
  if (name && !was) {
    if (fresh) shell.classList.add("instant");
    void pane.offsetWidth;
    shell.classList.add("picked");
    if (fresh) requestAnimationFrame(() => requestAnimationFrame(() => shell.classList.remove("instant")));
  } else if (!name) shell.classList.remove("picked");
  document.body.classList.add("bpwide");
  document.body.classList.toggle("bpopen", !!name);
  if (!envPage.leaving) {
    envPage.leaving = true;
    state.cleanup.push(() => {
      envPage.leaving = false;
      if (!/^#\/environments(\/|\?|$)/.test(location.hash)) document.body.classList.remove("bpwide", "bpopen");
    });
  }
  return { pane, slidingOut: !name && was && bpNarrow() };
}
const envHead = (title, small, acts = "") => `<div class="bpbar"><a class="bpback" href="${envLink("")}" title="All environments" aria-label="All environments">←</a><h1>${title}${small ? ` <small>${small}</small>` : ""}</h1>
  <span class="spacer"></span><div class="acts">${acts}</div></div>`;
export async function viewEnvironments(name = "") {
  if (state.where) { location.replace("#/environments"); return; }
  const me = routeNow();
  const [list, catalog, places] = await Promise.all([api("/envs"), api("/toolsets"), api("/env-places")]);
  if (routeLeft(me)) return;
  const { pane, slidingOut } = envLayout(list, catalog, name);
  const x = name && list.find((y) => y.name === name);
  const fill = () => {
    if (!name && $main.querySelector(".bpshell.picked")) return;
    if (!name) {
      pane.innerHTML = `${envHead('<span class="muted" style="font-weight:400">No environment open</span>', "")}<div class="bpintro"><div class="bpintrobox">
        <h2>${list.length ? "Pick an environment" : "No environments yet"}</h2>
        <p>A list of tools and packages with a name, to add to a Docker image or a VM. The built-in ones are wjtest's; copy one to change its tools.</p>
        <p class="muted">Put one on an image or a VM from its menu there (Add an environment…). When its tools change, it's built again where it's on when it's next run.</p>
        <div class="row" style="justify-content:center">${btn("New environment…", { envnew: "1" }, list.length ? "" : "primary")}</div></div></div>`;
      return;
    }
    if (!x) { pane.innerHTML = `${envHead(esc(name), "")}<div class="bpbody"><div class="empty">There's no environment ${esc(name)} (any more).</div></div>`; return; }
    const tools = [].concat(x.toolsets).map((id) => envToolLabel(catalog, id)), pks = envPkTxt(x.packages);
    const chips = (l) => `<span class="chiplist">${l.map((t) => `<span class="pkchip">${esc(t)}</span>`).join("")}</span>`;
    const placesOf = (vm) => {
      const ps = x.on.filter((p) => p.vm === vm);
      return ps.length ? `<div class="envplaces">${ps.map((p) => {
        const r = { ...p, env: x.name };
        return `<div class="envplace"><span class="mono">${esc(placeName(p.target))}</span> ${aliasCell("env", envRef(r), p.alias ? [p.alias] : [])} ${envState(r)}</div>`;
      }).join("")}</div>` : '<div class="muted">None.</div>';
    };
    const acts = x.builtin ? btn("Copy…", { envcopy: x.name, title: "A custom copy with its tools, to change" }) : menu([btn("Edit…", { envedit: x.name }), menuSep,
      holdBtn("Remove", { act: `DELETE /envs/${x.name}`, label: `remove environment ${x.name}`, after: envLink(""),
        confirm: `Remove the environment ${x.name}${x.on.length ? ` from ${x.on.map((p) => placeName(p.target)).join(", ")}, with its aliases` : ""}? Its images stay until they're cleaned up.` })]);
    const sys = envSystems(x, catalog);
    pane.innerHTML = `${envHead(esc(x.name), (x.builtin ? "built in · " : "") + (x.on.length ? `on ${x.on.length} ${x.on.length === 1 ? "image or VM" : "images and VMs"}` : "not on anything yet"), acts)}
      <div class="bpinfo">${x.description ? `${esc(x.description)} <span class="muted">· </span>` : ""}<span class="muted">${sys.length ? `goes on ${esc(sys.join(", "))}` : "its tools can't be together on any system"}</span>
        ${x.base ? `<div>Built on ${envBaseHtml(x.base)} <span class="muted">· its tools are there already: this one's layer goes on that one's</span></div>` : ""}
        ${(() => { const on = list.filter((y) => envBaseNames(y.base).includes(x.name)); return on.length ? `<div class="muted">Built on it: ${on.map((y) => `<a href="${envLink(y.name)}">${esc(y.name)}</a>`).join(", ")}</div>` : ""; })()}
        ${x.problem ? `<div>${badge("problem", "bad")} <span class="muted">${esc(x.problem)}</span></div>` : ""}</div>
      <div class="bpbody">
        <h3 class="bpsub">Tools</h3>${tools.length ? chips(tools) : '<div class="muted">None.</div>'}
        ${pks.length ? `<h3 class="bpsub">Packages</h3>${chips(pks)}` : ""}
        <h3 class="bpsub">Docker images</h3>${placesOf(false)}
        <h3 class="bpsub">VMs</h3>${placesOf(true)}
      </div>`;
  };
  if (slidingOut) setTimeout(fill, 300); else fill();
  $main.onclick = async (ev) => {
    const b = ev.target.closest("[data-envnew], [data-envedit], [data-envcopy]");
    if (!b || b.closest("dialog")) return;
    try {
      if (b.dataset.envnew) await envDialog(null, { list, catalog, places });
      else if (b.dataset.envcopy) await envDialog(null, { list, catalog, places, copyOf: list.find((y) => y.name === b.dataset.envcopy) });
      else await envDialog(list.find((y) => y.name === b.dataset.envedit), { list, catalog, places });
    } catch (err) { toast(err.message, true); }
  };
  state.cleanup.push(() => { $main.onclick = null; });
}
// What an environment is built on: a+b merged, a@b each on the next.
const envBaseNames = (base) => String(base || "").split(/[+@]/).filter(Boolean);
const envBaseHtml = (base) => String(base).split(/([+@])/).map((t) => (t === "+" || t === "@" ? `<span class="muted">${t}</span>`
  : `<a href="${envLink(t)}">${esc(t)}</a>`)).join("");
// Why an environment's tools or packages can't go on a place's system ("": they can).
export function envWhyNot(x, catalog, { family, distro }) {
  const bad = [].concat(x.toolsets || []).map((id) => catalog.find((t) => t.id === id.split("=")[0])).filter((t) => t && tpWhy({ family, distro }, t));
  if (bad.length) return `${bad.map((t) => t.label).join(", ")}: not available here`;
  const pk = x.packages || [];
  // As the build has it (vmenvs.msys2_packages).
  if (family === "windows" && (Array.isArray(pk) ? pk.length : (pk.windows || []).length || (!(pk.msys2 || []).length && ((pk.all || []).length || (pk["*"] || []).length)))) return "its packages are Linux's";
  // vmenvs.mac_packages
  if (family === "macos" && (Array.isArray(pk) ? pk.length : !(pk.macos || []).length && ((pk.all || []).length || (pk["*"] || []).length))) return "its packages are Linux's";
  return "";
}
// An environment made (x null; on: where it's put too) or changed. It isn't for one system: without `on`,
// every tool is there to choose.
export async function envDialog(x, { list, catalog, places, on = "", copyOf = null }) {
    const src = x || copyOf;
    let ps, typed = !!src;
    const al = await api("/aliases").catch(() => ({}));
    const taken = new Set([...Object.keys(al.aliases || {}), ...Object.keys(al.layers || {}), ...list.map((y) => y.name)]);
    const f = await dialog(x ? `Edit ${x.name}` : copyOf ? `Copy ${copyOf.name}` : on ? `New environment on ${placeName(on)}` : "New environment", `${field("Environment", `<input name="n" class="text" value="${esc(x ? x.name : copyOf ? `${copyOf.name}-custom` : "")}" pattern="[a-z0-9][a-z0-9_\\-]{0,47}" required autocomplete="off" placeholder="named from its tools">`,
      "say what's in it, such as git-python")}
${field("Built on", `<input name="base" class="text" list="envbases" value="${esc(src?.base || "")}" autocomplete="off" spellcheck="false"
        pattern="[a-z0-9][a-z0-9_\\-]{0,47}([+@][a-z0-9][a-z0-9_\\-]{0,47})*" placeholder="nothing: the machine's own setup">
      <datalist id="envbases">${list.filter((y) => y.name !== x?.name).map((y) => `<option value="${esc(y.name)}">`).join("")}</datalist>`,
      "another environment its layer goes on, whose tools are there already: <span class=\"mono\">a</span>, <span class=\"mono\">a+b</span> (merged) or <span class=\"mono\">a@b</span> (a on b)")}
<div class="envpick"></div>
      ${x ? '<p class="muted">The next time it\'s used, a layer with these tools is built.</p>' : !on ? "" : '<label class="opt"><input type="checkbox" name="build" checked> Build it now</label>'}`, { submit: x ? "Save" : "Make it", wide: true, cls: "envdlg", onOpen: async (dlg) => {
      const box = dlg.querySelector(".envpick");
      const nameIn = dlg.querySelector("[name=n]");
      nameIn.addEventListener("input", () => { typed = !!nameIn.value; });
      const draw = () => {
        // Named from what's chosen until a name is typed.
        if (!typed) nameIn.value = ps.chosen.size ? envNameFor(tpChosen(ps), taken) : tpExtra(ps).length ? envNameFor(tpExtra(ps), taken) : "";
        const root = document.createElement("div");       // a new one: the old one's events go with it
        root.innerHTML = toolPickerHtml(ps);
        box.replaceChildren(root);
        wireToolPicker(root, ps);
        check();
      };
      // What can't be had together, or where it is already: said at once, and it can't be saved.
      const ok = dlg.querySelector("[type=submit], button.primary");
      const check = () => {
        const req = { toolsets: tpAsked(ps), packages: tpPackages(ps) };
        const no = tpTogether(ps) || tpMsys2Why(req.toolsets, req.packages)
          || (x ? x.on.map((o) => places.find((p) => p.value === o.target)).filter((p) => p && !envWhyNot(x, catalog, p) && envWhyNot(req, catalog, p))
            .map((p) => `It's on ${p.name}. ${envWhyNot(req, catalog, p)}.`)[0] : "") || "";
        const el = box.querySelector(".tpno");
        if (el) el.innerHTML = no ? `${badge("problem", "bad")} ${esc(no)}` : "";
        if (ok) ok.disabled = !!no;
      };
      ps = newToolPicker(draw);
      ps.any = !on;
      ps.check = check;
      ps.catalog = catalog;
      ps.chosen = new Set(src ? [].concat(src.toolsets).map((t) => t.split("=")[0]) : []);
      ps.pins = Object.fromEntries((src ? [].concat(src.toolsets) : []).filter((t) => t.includes("=")).map((t) => [t.split("=")[0], t.slice(t.indexOf("=") + 1)]));
      // Other packages, a list per package family: "" is for every one without its own.
      const pk = src ? src.packages : [];
      ps.lists = Array.isArray(pk) ? { "": pk.join(" ") } : Object.fromEntries(Object.entries(pk).map(([f, l]) => [f === "all" || f === "*" ? "" : f, [].concat(l).join(" ")]));
      ps.noneFor = Array.isArray(pk) ? [] : Object.keys(pk).filter((f) => !pk[f].length);     // an empty list: none there
      ps.listFor = "";
      ps.extra = ps.lists[""] || "";
      const fit = (t) => {
        const p = places.find((y) => y.value === t) || places[0];
        Object.assign(ps, { family: p?.family || "", distro: p?.distro || "" });
        // Other packages: Windows' list there, Linux's elsewhere.
        const f = PK_LIST[ps.family] || (Object.values(PK_LIST).includes(ps.listFor) ? "" : ps.listFor);
        if (f !== ps.listFor) {
          ps.lists[ps.listFor] = ps.extra;
          ps.listFor = f;
          ps.extra = ps.lists[f] || "";
        }
        draw();
      };
      if (on) fit(on);
      else draw();
    } });
    if (!f) return;
    const name = f.n.trim();
    if (!x && taken.has(name)) throw new Error(`The name ${name} is already taken. Choose another name.`);
    const toolsets = tpAsked(ps).filter((id) => catalog.some((t) => t.id === id.split("=")[0]));
    const badVer = Object.entries(ps.pins || {}).find(([id, v]) => ps.chosen.has(id) && v && !TP_VERSION.test(v));
    if (badVer) throw new Error(`${badVer[0]}: "${badVer[1]}" isn't a version (4.4.2, or 4.4.* for the newest 4.4)`);
    const packages = tpPackages(ps);
    const base = (f.base || "").trim();
    if (x && envBaseNames(base).includes(x.name)) throw new Error(`${x.name} can't be built on itself.`);
    if (!base && !toolsets.length && !(Array.isArray(packages) ? packages : Object.values(packages).flat()).length) throw new Error("Choose at least one tool or package.");
    tpNeedsMsys2(toolsets, packages);
    const at = !x && places.find((p) => p.value === on), no = at ? envWhyNot({ toolsets, packages }, catalog, at) : "";
    if (no) throw new Error(`It can't go on ${at.name}: ${no}.`);
    if (x && name !== x.name) await api(`/envs/${encodeURIComponent(x.name)}/rename`, { method: "POST", body: { name } });
    await api(`/envs/${encodeURIComponent(name)}`, { method: "PUT", body: { toolsets, packages, base } });
    if (on) {
      await api(`/envs/${encodeURIComponent(name)}/places`, { method: "POST", body: { target: on } });
      if (f.build) { await buildEnv(`${name}@${on}`); return; }
    }
    toast(x ? `${name} saved` : on ? `${name} made` : `${name} made. Next: put it on an image or VM.`);
    if (!on && /^#\/environments(\/|$)/.test(location.hash) && location.hash !== envLink(name)) { location.hash = envLink(name); return; }
    refreshSoon(0);
}
