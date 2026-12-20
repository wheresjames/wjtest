// wjtest's web UI: Add a device (Physical › Add device): a phone or tablet plugged into this
// computer (or the picked node's) joined as a test device, in steps as Add an environment is:
// Connect (what wjtest's adb sees plugged in, asked again every few seconds), Allow (the phone's
// "Allow USB debugging?" prompt, for wjtest's own adb key), Name (host/<name>, and what a run
// does with it). POST /phones joins it. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, onNode, pageHead } from "./screentools.js";
import { acardHtml, afld } from "./addmachine.js";

const STEPS = [["connect", "Connect"], ["allow", "Allow"], ["name", "Name"]];
const NAME_RE = /^[a-z][a-z0-9-]{0,31}$/;
const ad = { seen: [], tools: "", manage: false, serial: "", name: "", named: false, awake: true, tidy: true, step: "connect",
  busy: false, timer: 0, where: "", address: "", netMsg: "", pairAt: "", code: "" };
const ADDRESS_RE = /^[A-Za-z0-9][A-Za-z0-9.-]*:\d{1,5}$/;

const picked = () => ad.seen.find((d) => d.serial === ad.serial);
const allowed = () => picked()?.adb === "device";
// A name from what it is: "SM S901B" -> sm-s901b; a Pixel 7 -> pixel-7.
const nameFor = (d) => (d?.model || "phone").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^[^a-z]+|-+$/g, "").slice(0, 32) || "phone";

export async function viewAddDevice() {
  Object.assign(ad, { serial: "", name: "", named: false, awake: true, tidy: true, step: "connect", busy: false, where: state.where || "",
    address: "", netMsg: "", pairAt: "", code: "" });
  state.refresh = () => {};                // a form: not redrawn by the node's events
  await look();
  render();
  clearInterval(ad.timer);
  // What's plugged in, again every few seconds while the page is shown (a phone plugged in, allowed).
  ad.timer = setInterval(async () => {
    if (!/(^|\/)adddevice$/.test(location.hash.replace(/^#\/?/, "")) || (state.where || "") !== ad.where) { clearInterval(ad.timer); return; }
    const was = JSON.stringify(ad.seen);
    await look();
    if (JSON.stringify(ad.seen) !== was && !ad.busy) render();
  }, 3000);
}

async function look() {
  try {
    const r = await api("/phones", { quiet: true });
    Object.assign(ad, { seen: r.seen || [], tools: r.tools || "", manage: r.manage });
  } catch (e) {
    Object.assign(ad, { seen: [], tools: e.message });
  }
  if (!ad.serial && ad.seen.length === 1) ad.serial = ad.seen[0].serial;     // the only one: picked
  if (!ad.named) ad.name = nameFor(picked());
}

function render() {
  const f = document.activeElement, id = f?.id, at = f?.selectionStart;
  const i = STEPS.findIndex(([k]) => k === ad.step);
  const tabs = STEPS.map(([k, l], n) => `<button type="button" role="tab" data-adstep="${k}" class="${k === ad.step ? "on" : ""}" aria-selected="${k === ad.step}"${n > 0 && !ad.serial ? " disabled" : ""}>
    <span class="anum">${n + 1}</span><span>${esc(l)}</span></button>`).join("");
  const next = STEPS[i + 1];
  const ok = { connect: Boolean(ad.serial), allow: allowed(), name: NAME_RE.test(ad.name) }[ad.step];
  const can = Boolean(ad.serial) && NAME_RE.test(ad.name) && ad.manage && !ad.busy;
  $main.innerHTML = `<a class="back" href="${link("machines/physical")}">← Physical</a>${pageHead("Add a device", { small: onNode() || "on this computer" })}
    <div class="addpage startpage aepage">
      <div class="sttabrow"><nav class="ptabs sttabs" role="tablist" aria-label="Steps">${tabs}</nav>
        <div class="stbar">${btn("Cancel", { href: link("machines/physical") })}${can ? btn("Add", { adgo: "1" }, "primary")
          : '<button type="button" class="primary" disabled>Add</button>'}</div></div>
      <div class="stmsgline"><span class="muted st-msg">${esc(summary())}</span><span class="stnav">
        <button type="button" data-adstep="${STEPS[i - 1]?.[0] || ""}"${i > 0 ? "" : " disabled"}>← Back</button>
        ${next ? `<button type="button" data-adstep="${next[0]}"${ok ? ' class="primary"' : ""}${ad.serial ? "" : " disabled"}>Next →</button>` : ""}</span></div>
      <div class="stpane">${ad.step === "connect" ? connectCard() : ad.step === "allow" ? allowCard() : nameCard()}</div>
    </div>`;
  if (id) {
    const el = document.getElementById(id);
    el?.focus();
    if (el && at != null && el.setSelectionRange) el.setSelectionRange(at, at);
  }
  wire();
}

function summary() {
  if (!ad.manage) return `Phones are joined to ${state.where || "this computer"} by its own user, or someone with control of it`;
  const d = picked();
  if (!d) return "No device chosen yet";
  return `Joins ${d.model || d.serial} as host/${ad.name || "…"}${allowed() ? "" : " (allowed on the phone first)"}`;
}

function connectCard() {
  const where = state.where || "this computer";
  if (ad.tools) {
    return acardHtml(1, "Connect", "", `<p class="muted">${esc(ad.tools)}</p>
      <p>${btn("Add environment", { addhostenv: "android-emulator", title: "An Android version, with Android's tools (adb)" })}</p>`);
  }
  const rows = ad.seen.map((d) => {
    const st = d.adb === "device" ? badge("allowed", "ok") : d.adb === "unauthorized" ? badge("waiting for Allow", "warn")
      : d.adb === "no permissions" ? badge("no USB access", "bad") : badge(d.adb, "warn");
    return `<label class="trow${d.serial === ad.serial ? " on" : ""}"><input type="radio" name="ad-dev" data-addev="${esc(d.serial)}"${d.serial === ad.serial ? " checked" : ""}>
      <span class="tname"><strong>${esc(d.model || "Android device")}</strong> <span class="muted mono">${esc(d.serial)}</span>
        <small>${d.usb ? `USB ${esc(d.usb)}` : "over the network"}</small></span><span class="tpk">${st}</span></label>`;
  }).join("");
  return acardHtml(1, "Connect", "", `${rows ? `<div class="tlist">${rows}</div>` : `<p class="muted"><span class="pspin"></span> Nothing plugged into ${esc(where)} that adb sees yet: looking again every few seconds.</p>`}
    <ol class="muted anote adsteps">
      <li>On the phone: Settings › About phone, tap <em>Build number</em> seven times (Developer options on).</li>
      <li>Settings › System › Developer options: turn on <em>USB debugging</em>.</li>
      <li>Plug it into ${esc(where)} with a cable that carries data (not a charge-only one).</li></ol>
    <div class="adnet"><strong>On the network</strong>
      <span class="adnetrow"><input id="ad-address" class="text mono" autocomplete="off" spellcheck="false" value="${esc(ad.address)}" placeholder="192.168.1.20:5555">
        <button type="button" data-adconnect${netReady() && !ad.busy ? "" : " disabled"}>Connect</button></span>
      <small class="muted">${ad.netMsg ? esc(ad.netMsg) : "The IP address and port its Wireless debugging screen shows"}</small>
      <details class="adpair"${ad.pairAt || ad.code ? " open" : ""}><summary>Not paired with ${esc(where)} yet</summary>
        <span class="adnetrow"><input id="ad-pairat" class="text mono" autocomplete="off" spellcheck="false" value="${esc(ad.pairAt)}" placeholder="192.168.1.20:37099">
          <input id="ad-code" class="text mono" autocomplete="off" inputmode="numeric" maxlength="6" value="${esc(ad.code)}" placeholder="123456"></span>
        <small class="muted">Wireless debugging › Pair device with pairing code: the address and port it shows there, and the code</small></details></div>
    <p class="muted anote">A test phone is best without a PIN or pattern: a run can't unlock one. Its own apps and data are left alone; the apps a run installs are removed after.</p>`);
}

function allowCard() {
  const d = picked();
  if (!d) return acardHtml(2, "Allow", "", '<p class="muted">Pick the device first (Connect).</p>');
  if (d.adb === "device") {
    return acardHtml(2, "Allow", "", `<p>${badge("allowed", "ok")} ${esc(d.model || d.serial)} lets wjtest's adb on ${esc(state.where || "this computer")} use it.</p>`);
  }
  if (d.adb === "no permissions") {
    return acardHtml(2, "Allow", "", `<p>${badge("no USB access", "bad")} The account wjtest runs as can't open the USB device.</p>
      <p class="muted">On Linux: a udev rule for Android devices (the <code>android-udev-rules</code> package, or the account in the <code>plugdev</code> group), then unplug it and plug it in again.</p>`);
  }
  return acardHtml(2, "Allow", "", `<p><span class="pspin"></span> Waiting for the phone to allow wjtest's adb (looking again every few seconds).</p>
    <ol class="muted anote adsteps"><li>Unlock the phone.</li>
      <li>On its <em>Allow USB debugging?</em> prompt, tick <em>Always allow from this computer</em> and tap <em>Allow</em>.</li>
      <li>No prompt? Unplug it and plug it in again (or Developer options › Revoke USB debugging authorizations, then plug it in).</li></ol>
    <p class="muted anote">It can be added before it's allowed: its card says so until it is.</p>`);
}

function nameCard() {
  const bad = ad.name && !NAME_RE.test(ad.name);
  return acardHtml(3, "Name", "", `<div class="afields">
      ${afld("Name", `<input id="ad-name" class="text" autocomplete="off" spellcheck="false" value="${esc(ad.name)}" placeholder="galaxy">`,
        bad ? '<span class="warn">lowercase letters, digits and -, a letter first</span>' : `host/${esc(ad.name || "name")} in wjtest's commands; android@host/${esc(ad.name || "name")} in a project's [targets]`)}
    </div>
    <label class="opt"><input type="checkbox" id="ad-awake"${ad.awake ? " checked" : ""}> Keep its screen on while a run uses it
      <small class="muted">and dismiss a lock screen that has no PIN</small></label>
    <label class="opt"><input type="checkbox" id="ad-tidy"${ad.tidy ? " checked" : ""}> Remove the apps a run installs, after it
      <small class="muted">then show the home screen; nothing else on the phone is touched</small></label>`);
}

function wire() {
  $main.querySelectorAll("[data-adstep]").forEach((b) => b.addEventListener("click", () => {
    if (b.disabled || !b.dataset.adstep) return;
    ad.step = b.dataset.adstep;
    render();
  }));
  $main.querySelectorAll("[data-addev]").forEach((r) => r.addEventListener("change", () => {
    ad.serial = r.dataset.addev;
    if (!ad.named) ad.name = nameFor(picked());
    render();
  }));
  const name = $main.querySelector("#ad-name");
  name?.addEventListener("input", () => { ad.name = name.value.trim(); ad.named = true; render(); });
  $main.querySelector("#ad-awake")?.addEventListener("change", (e) => { ad.awake = e.target.checked; });
  $main.querySelector("#ad-tidy")?.addEventListener("change", (e) => { ad.tidy = e.target.checked; });
  $main.querySelector("[data-adgo]")?.addEventListener("click", go);
  const addr = $main.querySelector("#ad-address");
  addr?.addEventListener("input", () => { ad.address = addr.value.trim(); ad.netMsg = ""; render(); });
  $main.querySelector("#ad-pairat")?.addEventListener("input", (e) => { ad.pairAt = e.target.value.trim(); render(); });
  $main.querySelector("#ad-code")?.addEventListener("input", (e) => { ad.code = e.target.value.trim(); render(); });
  addr?.addEventListener("keydown", (e) => { if (e.key === "Enter") $main.querySelector("[data-adconnect]")?.click(); });
  $main.querySelector("[data-adconnect]")?.addEventListener("click", connectNet);
}

// An address, and its pairing (both or neither) as wireless debugging shows them.
const netReady = () => ADDRESS_RE.test(ad.address) && (!ad.pairAt && !ad.code || (ADDRESS_RE.test(ad.pairAt) && /^\d{6}$/.test(ad.code)));

// A phone on the network: wjtest's adb connected to it (paired first when asked), then listed (and picked) as one plugged in.
async function connectNet() {
  ad.busy = true;
  ad.netMsg = `connecting to ${ad.address}…`;
  render();
  try {
    await api("/phones/connect", { method: "POST", body: { address: ad.address, ...(ad.pairAt ? { pair: ad.pairAt, code: ad.code } : {}) } });
    Object.assign(ad, { pairAt: "", code: "" });
    ad.serial = ad.address;
    ad.netMsg = `connected to ${ad.address}`;
    await look();
  } catch (e) {
    ad.netMsg = e.message;
  }
  ad.busy = false;
  render();
}

async function go() {
  ad.busy = true;
  render();
  try {
    const r = await api("/phones", { method: "POST", body: { serial: ad.serial, name: ad.name, awake: ad.awake, tidy: ad.tidy } });
    toast(`${r.name} added: host/${r.name}`);
    clearInterval(ad.timer);
    location.hash = link("machines/physical");
  } catch (e) {
    toast(e.message, true);
    ad.busy = false;
    render();
  }
}
