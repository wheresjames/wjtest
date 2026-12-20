// wjtest's web UI: an environment on a computer in detail (its name on Physical's tree), in tabs
// as a disk's and a Docker image's are: Overview, Files (its folder, read-only), Packages (what
// conda-forge installed, and an Android SDK's packages) and Log (its build job's). A kept Android
// device's Overview, from its row's own facts and its profile. A phone's Overview (its record,
// how it is, its settings) and Device (what the phone itself says: Android, hardware, battery...).

import { api, esc, toast } from "./helpers.js";
import { badge } from "./screentools.js";
import { ago, kindTag } from "./views.js";
import { tabsDialog } from "./workbench.js";
import { browseFiles, n0, sizeTxt } from "./disks.js";
import { PHONE_STATE, phoneWhat } from "./hardware.js";

const ENV_TAB = "wjtest.hostEnvTab";
const KEPT_TAB = "wjtest.keptDeviceTab";
const PHONE_TAB = "wjtest.phoneTab";
const row = (k, v) => (v ? `<tr><th>${k}</th><td>${v}</td></tr>` : "");
const copy = (v) => ` <button type="button" class="ecopy" data-dcopy="${esc(v)}" title="Copy">Copy</button>`;
const when = (iso) => (iso ? `${esc(String(iso).replace("T", " "))} <span class="muted">· ${ago(Date.parse(iso) / 1000)}</span>` : "");

export async function hostEnvDetails(name) {
  let x;
  try { x = await api(`/hostenvs/${encodeURIComponent(name)}`); } catch (e) { toast(e.message, true); return; }
  const tools = x.toolsets || [];
  const devs = (x.devices || []).map((d) => `${esc(d.kept || d.device || d.serial)} ${badge("running", "live")} <span class="muted">${esc(d.serial)}</span>`);
  const kept = (x.kept_devices || []).map((k) => `${esc(k.name)} <span class="muted">${esc(k.device || "")} · ${esc(k.owner || "")}</span>`);
  const lic = Object.entries(x.licenses || {}).map(([k, v]) => `${esc(k)} <span class="muted">${esc(typeof v === "string" ? v : v?.how || "")}</span>`);

  const overview = `<table class="kv"><tbody>
      ${row("Folder", `<code>${esc(x.name)}</code>${copy(x.name)}`)}
      ${row("Is", x.envs?.length ? x.envs.map((e) => `<code>${esc(e)}</code>`).join(", ") : '<span class="muted">no named environment: its toolsets</span>')}
      ${row("Toolsets", tools.map((t) => `<code>${esc(t)}</code>`).join(" "))}
      ${row("Android", x.android ? `${esc(x.android.name)} <span class="muted">(API ${x.android.api})</span>` : "")}
      ${row("Built", x.complete ? `${when(x.built)}${x.seconds ? ` <span class="muted">· in ${x.seconds} s</span>` : ""}` : '<span class="bad">unfinished</span> <span class="muted">a build that didn\'t finish (or one under way)</span>')}
      ${row("Last used", when(x.used))}
      ${row("Size", `${sizeTxt(x.bytes || 0)} <span class="muted">(${n0(x.bytes || 0)} bytes; files hard-linked from conda's cache once)</span>`)}
      ${row("Kept", x.kept ? "yes: never removed by Clean up" : "no: removed when unused for [host] unused_tools_days")}
      ${row("For", [x.family, x.arch].filter(Boolean).map(esc).join(" · "))}
      ${row("Licences", lic.join("<br>"))}
      ${row("Devices", devs.join("<br>"))}
      ${row("Kept devices", kept.join("<br>"))}
      ${row("In use", x.in_use ? "yes: an Android device runs from it" : "")}
    </tbody></table>`;

  const files = `<div class="dtools"><div class="dtool"><button type="button" data-hebrowse="1">Browse files</button>
    <span class="muted">its folder, read-only: <code>env</code> is the conda environment, with the tools' own downloads in it</span></div></div>`;

  const inst = x.installed || [];
  const sdk = x.sdk || [];
  const table = (rows) => `<table class="files"><tbody>${rows.map(([a, b]) => `<tr><td class="mono">${esc(a)}</td><td class="mono">${esc(b)}</td></tr>`).join("")}</tbody></table>`;
  const packages = [sdk.length ? `<div><strong>Android SDK</strong> <span class="muted">(${sdk.length})</span></div>${table(sdk.map((p) => [p.path, p.version]))}` : "",
    inst.length ? `<div><strong>From conda-forge</strong> <span class="muted">(${inst.length}${x.packages?.length ? `; asked for: ${esc(x.packages.join(" "))}` : ""})</span></div>${table(inst.map((p) => [p.name, p.version]))}` : ""]
    .filter(Boolean).join("") || '<p class="muted">No packages recorded (an unfinished build).</p>';

  const log = x.job ? `<p class="muted asmall">Job <a href="#/jobs/${esc(x.job.id)}">${esc(x.job.id)}</a> · ${esc(x.job.state || "")}${x.job.created ? ` · ${ago(x.job.created)}` : ""}</p><pre class="log" data-helog>Loading…</pre>`
    : '<p class="muted">No build job recorded here.</p>';

  const tabs = [["overview", "Overview", overview], ["files", "Files", files], ["packages", "Packages", packages], ["log", "Log", log]];
  const label = x.envs?.length ? x.envs.join(", ") : tools.join(" ") || x.name;
  const summary = `<div class="dsum">${kindTag("env", "environment")} <span class="dsumlabel">${esc(label)}</span>${x.kept ? badge("kept", "ok") : ""}${x.in_use ? badge("in use", "live") : ""}
    <span class="spacer"></span><span class="muted">${sizeTxt(x.bytes || 0)}</span></div>`;
  // Its build log, asked for as the dialog opens (whichever tab it opens on), shown when it comes.
  if (x.job) {
    api(`/jobs/${encodeURIComponent(x.job.id)}/log`).then((t) => {
      const lines = String(t).replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "").split(/\r?\n/);
      return (lines.length > 2000 ? ["…", ...lines.slice(-2000)] : lines).join("\n").trim() || "(an empty log)";
    }, (e) => `Its log couldn't be read: ${e.message}`).then((text) => {
      const el = document.querySelector("dialog[open] [data-helog]");
      if (el) el.textContent = text;
    });
  }
  await tabsDialog(label, summary, tabs, { memo: ENV_TAB, onClick: async (ev, dlg) => {
    if (ev.target.closest("[data-hebrowse]")) {
      dlg.close();
      const at = `/hostenvs/${encodeURIComponent(name)}`;
      const q = (path) => new URLSearchParams({ path }).toString();
      browseFiles(`Files of ${label}`, { ls: (path) => `${at}/ls?${q(path)}`, cat: (path) => `${at}/cat?${q(path)}` },
        "The environment's folder on this computer, as it is now. Read-only here.");
    }
  } });
}

// A kept Android device: what it is and where it stands (its row's facts; its profile's hardware).
export async function keptDeviceDetails(name) {
  let kept, dev;
  try {
    [kept, dev] = await Promise.all([api("/host-devices"), api("/android/devices").catch(() => null)]);
  } catch (e) { toast(e.message, true); return; }
  const k = (kept.kept || []).find((x) => x.name === name);
  if (!k) { toast(`no kept device ${name} here`, true); return; }
  const m = /^android-(\d+)(?::([a-z0-9-]+))?$/.exec(k.device || "");
  const api_ = m ? Number(m[1]) : 0, pid = m?.[2] || "phone";
  const ver = dev?.versions?.find((v) => v.api === api_);
  const prof = dev?.profiles?.find((p) => p.id === pid);
  const hw = prof ? [prof.label, prof.memory ? `${(prof.memory / 1024).toFixed(1).replace(/\.0$/, "")} GB` : "", prof.cpus ? `${prof.cpus} CPUs` : "",
    prof.storage ? `${prof.storage} GB storage` : "", prof.width ? `${prof.width} × ${prof.height}` : ""].filter(Boolean).join(" · ") : esc(pid);
  const overview = `<table class="kv"><tbody>
      ${row("Name", `<code>${esc(k.name)}</code>`)}
      ${row("Android", ver ? `${esc(ver.name)} <span class="muted">(API ${api_})</span>` : api_ ? `API ${api_}` : "")}
      ${row("Profile", hw)}
      ${row("Device", `<code>${esc(k.device || "")}</code>`)}
      ${row("State", k.running ? `${badge("running", "live")} <span class="muted">${esc(k.running)}</span>` : `${badge("stopped", "")} <span class="muted">started again as it was left</span>`)}
      ${row("Owner", esc(k.owner || ""))}
      ${row("Made", k.made ? `${esc(new Date(k.made * 1000).toLocaleString())} <span class="muted">· ${ago(k.made)}</span>` : "")}
      ${row("Environment", k.env ? `<code>${esc(k.env)}</code>` : "")}
      ${row("Its state", "its own copy of the clean device, saved when it stops; one copy runs at a time")}
    </tbody></table>`;
  const summary = `<div class="dsum">${kindTag("instance", "device")} <span class="dsumlabel">${esc(k.name)}</span>${badge("kept", "ok")}
    <span class="spacer"></span><span class="muted">${esc(ver?.name || k.device || "")}</span></div>`;
  await tabsDialog(k.name, summary, [["overview", "Overview", overview]], { memo: KEPT_TAB });
}

// A phone or tablet joined to this computer (Physical's card): its record and how it is, and
// what the phone says of itself when it answers (GET /host-devices/<serial>/details).
export async function phoneDetails(name) {
  let ph;
  try { ph = await api("/phones"); } catch (e) { toast(e.message, true); return; }
  const p = (ph.phones || []).find((x) => x.name === name);
  if (!p) { toast(`no phone ${name} here`, true); return; }
  const h = p.health || {}, [label, tone] = PHONE_STATE[h.state] || [h.state || "unknown", "warn"];
  const answers = ["ready", "locked"].includes(h.state);
  const d = answers ? await api(`/host-devices/${encodeURIComponent(p.serial)}/details`).catch((e) => ({ error: e.message })) : null;
  const overview = `<table class="kv"><tbody>
      ${row("Name", `<code>host/${esc(p.name)}</code>${copy(`host/${p.name}`)}`)}
      ${row("Is", esc(phoneWhat(p)))}
      ${row("Serial", `<code>${esc(p.serial)}</code>${copy(p.serial)}`)}
      ${row("Target", p.device ? `<code>${esc(p.device)}</code>` : "")}
      ${row("State", `${badge(label, tone)}${h.why ? ` <span class="muted">${esc(h.why)}</span>` : ""}`)}
      ${row("In use", p.held ? `${esc(p.held)}${p.held_since ? ` <span class="muted">· since ${ago(p.held_since)}</span>` : ""}` : "")}
      ${row("Battery", h.battery != null ? `${h.battery}%${h.charging ? " · charging" : ""}` : "")}
      ${row("Screen", h.screen_on != null ? (h.screen_on ? "on" : "off") : "")}
      ${row("During a run", p.awake !== false ? "the screen kept on, a lock screen without a PIN dismissed" : "the screen left as it is")}
      ${row("After a run", p.tidy !== false ? "the apps it installed removed, the home screen shown" : "the apps it installed kept")}
      ${row("Added", `${esc(p.added_by || "?")} <span class="muted">· ${ago(p.added)}</span>`)}
    </tbody></table>`;
  const device = !answers ? `<p class="muted">${esc(h.why || `It's ${label}: it says nothing of itself until it answers.`)}</p>`
    : d.error ? `<p class="bad">${esc(d.error)}</p>`
    : `<div class="devdetails">${d.sections.map((s) => `<section class="panel"><h4>${esc(s.title)}</h4><dl>${
      s.rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></section>`).join("")}</div>`;
  const summary = `<div class="dsum">${kindTag("instance", "device")} <span class="dsumlabel">${esc(p.name)}</span>${badge("phone", "")}
    ${p.held ? badge(`in use · ${p.held}`, "live") : badge(label, tone)}<span class="spacer"></span><span class="muted">${esc(phoneWhat(p))}</span></div>`;
  await tabsDialog(p.name, summary, [["overview", "Overview", overview], ["device", "Device", device]], { memo: PHONE_TAB });
}
