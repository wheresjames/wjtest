// wjtest's web UI: licences a toolset can't be installed without (licenses.py). Settings ›
// Licences lists them with Accept and Withdraw; a run or start stopped for one (its error says
// "wjtest licenses accept <id>") offers a Review licence… button. Accepting is this computer's
// own user's: wjtestd refuses another computer's and an AI agent's.
import { $main } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, guardBtn, pageHead } from "./screentools.js";
import { dialog } from "./workbench.js";

// The licences an error's text says stopped it (licenses.refusal_text's sentence, not the
// warning about changed terms, which stops nothing), each once.
export const licencesIn = (text) => [...new Set([...String(text || "")
  .matchAll(/isn't accepted on this computer: read it \([^)]*\), then accept it with wjtest licenses accept ([a-z0-9][a-z0-9-]*)/g)].map((m) => m[1]))];
// A Review licence… button for each (data-licaccept: theme.js opens the licence's dialog).
export const licenceBtns = (text) => licencesIn(text)
  .map((id) => btn("Review licence…", { licaccept: id, title: `Read ${id} and accept it on this computer` }, "primary")).join("");

// A note above a failed job's or run's log that stopped for a licence: its buttons ("" if none).
export const licenceNoteHtml = (text) => {
  const b = licenceBtns(text);
  return b ? `<div class="panel row" style="gap:10px;margin-bottom:12px">${badge("licence", "warn")}
    <span>It stopped for a licence that isn't accepted on this computer. Once it is, start it again.</span><span class="spacer"></span>${b}</div>` : "";
};

const STATE = { accepted: ["accepted", "ok"], outdated: ["changed since accepted", "warn"], "": ["not accepted", ""] };

// The licence shown (what it covers, its link), and accepted here when the person says so.
// Resolves to whether it was.
export async function acceptLicence(id) {
  let info;
  try { info = await api("/licenses", { local: true }); } catch (e) { toast(e.message, true); return false; }
  const x = (info.licenses || []).find((l) => l.id === id);
  if (!x) { toast(`no licence ${id} here`, true); return false; }
  if (!info.can_accept) { toast(info.why_not, true); return false; }
  const ok = await dialog(x.label, `<p>${esc(x.summary)}</p>
    <p><a href="${esc(x.url)}" target="_blank" rel="noopener">Read the licence ↗</a></p>
    <p class="muted">Accepting it lets wjtest install what needs it on this computer's machines. It stays accepted until it's withdrawn in Settings › Licences.</p>`,
  { submit: "Accept the licence" });
  if (!ok) return false;
  try {
    await api(`/licenses/${encodeURIComponent(id)}`, { method: "POST", body: { accept: true }, local: true });
    toast(`${x.label}: accepted; start it again`);
    return true;
  } catch (e) { toast(e.message, true); return false; }
}

export async function withdrawLicence(id) {
  try {
    await api(`/licenses/${encodeURIComponent(id)}`, { method: "POST", body: { accept: false }, local: true });
    toast(`${id}: withdrawn; what's built with it stays`);
  } catch (e) { toast(e.message, true); }
}

// Settings › Licences: each licence, whether it's accepted here, and Accept or Withdraw.
export async function viewLicences() {
  $main.innerHTML = pageHead("Licences", { info: "Licences some tools can't be installed without (Google's, for the Android SDK). "
    + "Each is accepted once on this computer, by its user: a run or environment that needs one asks for it first. "
    + "A licence whose terms changed since it was accepted keeps working, with a warning, until it's accepted again." })
    + '<div class="panel" id="licrows"><span class="muted">Loading…</span></div>';
  let info;
  try { info = await api("/licenses", { local: true }); } catch (e) { document.getElementById("licrows").innerHTML = `<span class="bad">${esc(e.message)}</span>`; return; }
  const rows = (info.licenses || []).map((x) => {
    const [word, cls] = STATE[x.state] || STATE[""];
    const acts = !info.can_accept ? ""
      : x.state === "accepted" ? guardBtn("Withdraw", { licwithdraw: x.id, title: "Nothing new is built with it; what's built stays." })
      : btn(x.state ? "Accept again…" : "Accept…", { licaccept: x.id }, "primary");
    return `<tr><td><strong>${esc(x.label)}</strong><div class="muted asmall">${esc(x.summary)} <a href="${esc(x.url)}" target="_blank" rel="noopener">Read it ↗</a></div></td>
      <td style="white-space:nowrap">${badge(word, cls)}${x.accepted ? ` <span class="muted asmall">${esc(x.accepted)}</span>` : ""}</td><td class="acts">${acts}</td></tr>`;
  }).join("");
  document.getElementById("licrows").innerHTML = `<table class="kv"><tbody>${rows}</tbody></table>`
    + (info.can_accept ? "" : `<p class="muted" style="margin:8px 0 0;padding:0 8px">${esc(info.why_not)}</p>`);
}
