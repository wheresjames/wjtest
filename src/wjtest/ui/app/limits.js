// Settings drawn from the daemon's list of them (daemon/nodesettings.py):
// Settings › System › Limits, and Access › Policies. Groups of rows: the name and what it does
// on the left, the control on the right. A number saves when its field is left (or on Enter),
// a choice or a switch when it's changed; each applies at once. A setting that's set offers
// Reset (its default again); one that isn't shows its default, muted.
import { api, esc } from "./helpers.js";

const fmt = (v) => (typeof v === "number" ? String(Math.round(v * 100) / 100) : String(v ?? ""));

function controlHtml(s, ro) {
  const v = s.value ?? s.default;
  const dis = ro ? " disabled" : "";
  if (s.kind === "switch") {
    return `<label class="switch" aria-label="${esc(s.label)}"><input type="checkbox" data-skey="${esc(s.key)}"${v ? " checked" : ""}${dis}><span class="track"></span></label>`;
  }
  if (s.kind === "choice") {
    return `<div class="seg${ro ? " ro" : ""}" role="radiogroup" aria-label="${esc(s.label)}">${s.choices.map(([c, l]) =>
      `<label><input type="radio" name="s-${esc(s.key)}" data-skey="${esc(s.key)}" value="${esc(c)}"${c === v ? " checked" : ""}${dis}>${esc(l)}</label>`).join("")}</div>`;
  }
  return `<span class="snum${s.value == null ? " isdef" : ""}"><input type="number" inputmode="decimal" data-skey="${esc(s.key)}" value="${esc(fmt(v))}"
      step="${s.step}" min="${s.zero ? 0 : s.low ?? ""}" max="${s.high ?? ""}" aria-label="${esc(s.label)}"${s.value == null ? ' title="The default"' : ""}${dis}><span class="sunit">${esc(s.unit)}</span></span>`;
}

// tester's password: "Your own" asks for it (kept outside config.toml: catalog/passwords.py).
const OWN_PW = "guests.password";

function rowHtml(s, ro) {
  const zero = s.zero ? ` <span class="snote">0: ${esc(s.zero)}.</span>` : "";
  const own = s.key === OWN_PW && !ro && (s.value ?? s.default) === "own"
    ? `<button type="button" class="sreset" data-sownpw="1" title="Change this account's password">Change…</button>` : "";
  const state = own + (!ro && s.value != null
    ? `<button type="button" class="sreset" data-sreset="${esc(s.key)}" title="Back to the default: ${esc(fmt(s.default))} ${esc(s.unit)}">Reset</button>` : "");
  return `<div class="setrow" data-srow="${esc(s.key)}"><div class="setinfo"><div class="setk">${esc(s.label)}</div>
      <div class="setd">${esc(s.help)}${zero}</div><div class="serr" hidden></div></div>
    <div class="setctl">${controlHtml(s, ro)}<span class="sstate">${state}</span></div></div>`;
}

// The groups named, each a heading and a panel of its rows. ro: shown, not changed.
export function settingsHtml(data, groups, ro) {
  return groups.map((g) => {
    const grp = data.groups.find((x) => x.key === g);
    const rows = data.settings.filter((s) => s.group === g);
    if (!grp || !rows.length) return "";
    return `<section class="sgroup"><div class="sghead"><h2>${esc(grp.label)}</h2><p>${esc(grp.help)}</p></div>
      <div class="panel setrows">${rows.map((s) => rowHtml(s, ro)).join("")}</div></section>`;
  }).join("");
}

// Saving: one setting at a time; its row drawn again from the daemon's answer.
export function wireSettings(root, data, ro) {
  if (!root || ro) return;
  const byKey = (k) => data.settings.find((s) => s.key === k);
  const redraw = (key, saved) => {
    const row = root.querySelector(`[data-srow="${CSS.escape(key)}"]`);
    if (!row) return;
    row.outerHTML = rowHtml(byKey(key), false);
    if (saved) {
      const st = root.querySelector(`[data-srow="${CSS.escape(key)}"] .sstate`);
      st.insertAdjacentHTML("afterbegin", '<span class="ssaved" aria-live="polite">✓ Saved</span>');
      setTimeout(() => st.querySelector(".ssaved")?.remove(), 1800);
    }
  };
  const fail = (key, msg) => {
    const row = root.querySelector(`[data-srow="${CSS.escape(key)}"]`);
    const err = row?.querySelector(".serr");
    if (!err) return;
    err.textContent = msg;
    err.hidden = false;
    row.querySelector(".snum")?.classList.add("bad");
  };
  const save = async (key, value) => {
    try {
      const r = await api("/settings", { method: "PATCH", body: { [key]: value }, quiet: true });
      data.settings = r.settings;
      redraw(key, true);
    } catch (e) {
      const msg = e.message.replace(/^[^:]*: /, "");
      fail(key, msg.charAt(0).toUpperCase() + msg.slice(1) + (/[.!?]$/.test(msg) ? "" : "."));
    }
  };
  root.addEventListener("change", (ev) => {
    const el = ev.target.closest("[data-skey]");
    if (!el) return;
    const s = byKey(el.dataset.skey);
    if (s.kind === "switch") { save(s.key, el.checked); return; }
    if (s.key === OWN_PW && el.value === "own") { ownPassword(); return; }
    if (s.kind === "choice") { save(s.key, el.value); return; }
    const raw = el.value.trim();
    if (raw === "") { save(s.key, null); return; }          // emptied: its default again
    const n = Number(raw);
    const low = s.zero ? 0 : s.low;
    if (!Number.isFinite(n)) { fail(s.key, "A number, please."); return; }
    if (low != null && n < low) { fail(s.key, `At least ${fmt(low)} ${s.unit}.`); return; }
    if (s.zero && n > 0 && s.low != null && n < s.low) { fail(s.key, `0, or at least ${fmt(s.low)} ${s.unit}.`); return; }
    if (s.high != null && n > s.high) { fail(s.key, `At most ${fmt(s.high)} ${s.unit}.`); return; }
    if (s.value == null && n === s.default) return;         // the default as it is
    save(s.key, n);
  });
  root.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && ev.target.matches(".snum input")) ev.target.blur();
    if (ev.key === "Escape" && ev.target.matches(".snum input")) { redraw(ev.target.dataset.skey, false); }
  });
  root.addEventListener("input", (ev) => {
    const row = ev.target.closest("[data-srow]");
    if (!row || !ev.target.matches(".snum input")) return;
    row.querySelector(".serr").hidden = true;
    row.querySelector(".snum").classList.remove("bad", "isdef");
  });
  root.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-sreset]");
    if (b) save(b.dataset.sreset, null);
    if (ev.target.closest("[data-sownpw]")) ownPassword();
  });
  // Your own: the password first (cancelled: the row as it was), then the choice with it.
  async function ownPassword() {
    const { ownPasswordDialog } = await import("./password.js");
    const cur = await api("/guest-password", { quiet: true }).catch(() => ({}));
    const pw = await ownPasswordDialog(cur.own || "");
    if (pw === null) { redraw(OWN_PW, false); return; }
    try {
      await api("/guest-password", { method: "PUT", body: { mode: "own", password: pw }, quiet: true });
      data.settings = (await api("/settings")).settings;
      redraw(OWN_PW, true);
    } catch (e) {
      redraw(OWN_PW, false);
      fail(OWN_PW, e.message.replace(/^[^:]*: /, ""));
    }
  }
}
