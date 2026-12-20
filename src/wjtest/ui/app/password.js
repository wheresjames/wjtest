// tester's password (catalog/passwords.py): a machine's Sign-in… dialog
// (what it has, copy it, choose its own) and the password field Settings' "Custom" asks for.
import { api, esc, toast } from "./helpers.js";
import { copyText } from "./errors.js";
import { dialog } from "./workbench.js";
import { infoTip } from "./screentools.js";

// A password field with Show, for a dialog's body.
export const passwordField = (name, value = "", label = "Password") => `<label class="fld"><span>${esc(label)}</span>
    <span class="pwfield"><input type="password" name="${esc(name)}" value="${esc(value)}" autocomplete="new-password" spellcheck="false" maxlength="64">
      <button type="button" class="pwshow" data-pwshow aria-label="Show the password">Show</button></span></label>`;

function wirePw(dlg) {
  dlg.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-pwshow]");
    if (b) {
      const inp = b.parentElement.querySelector("input");
      inp.type = inp.type === "password" ? "text" : "password";
      b.textContent = inp.type === "password" ? "Show" : "Hide";
      return;
    }
    const c = ev.target.closest("[data-pwcopy]");
    if (c) { ev.preventDefault(); copyText(c.dataset.pwcopy); }
  });
}

// "Custom" for this computer's machines: the password, or null (cancelled).
export async function ownPasswordDialog(current = "") {
  const r = await dialog("Custom password", `<p class="muted" style="margin-top:0">tester's password on this computer's VMs, from each one's next setup. Any OS takes it: up to 64 characters, no line breaks; Windows Server wants upper- and lower-case letters and a digit or symbol.</p>
    ${passwordField("password", current)}`, { submit: "Use it", onOpen: wirePw });
  return r ? r.password : null;
}

const SOURCE = { computer: "this computer's setting", machine: "its own choice", default: "wjtest's default" };
const COMPUTER = { default: "tester", own: "custom", random: "random, per machine" };

// A machine's Sign-in…: the account and password it has now, Copy, and its own choice.
export async function signinDialog(name) {
  const url = `/machines/${encodeURIComponent(name)}/password`;
  let info;
  try { info = await api(url); } catch (e) { toast(e.message, true); return; }
  const pw = info.password;
  const masked = (p) => `<span class="pwval mono" data-pwval="${esc(p)}">${"•".repeat(Math.min(p.length, 12))}</span>`;
  const now = pw == null
    ? `<p class="muted">Not built yet: it gets ${info.next === "tester" ? "<b>tester</b>" : "the password chosen below"} when it is.</p>`
    : `<div class="pwcard"><div><span class="muted">User</span><span class="mono">${esc(info.user)}</span></div>
        <div><span class="muted">Password</span>${masked(pw)}
          <span class="pwacts"><button type="button" data-pwreveal>Show</button><button type="button" data-pwcopy="${esc(pw)}">Copy</button></span></div></div>
      ${info.pending ? `<p class="pwpend">${esc(SOURCE[info.source] || "")} gives it another password: <b>Update setup</b> applies it (minutes; its base stays).</p>` : ""}`;
  const opt = (v, label, hint) => `<label class="pwopt"><input type="radio" name="mode" value="${v}"${info.mode === v ? " checked" : ""}><span><b>${label}</b>${hint ? `<small class="muted">${hint}</small>` : ""}</span></label>`;
  const body = `${now}
    <div class="pwopts"><div class="pwhead">Its password</div>
      ${opt("computer", "As this computer says", esc(COMPUTER[info.computer] || info.computer))}
      ${opt("default", "tester", "wjtest's default")}
      ${opt("random", "Random", "made for this machine, kept")}
      ${opt("own", "Its own", "")}
      <div class="pwown"${info.mode === "own" ? "" : " hidden"}>${passwordField("password", info.mode === "own" ? info.next : "")}</div></div>
    <p class="muted asmall">From its next setup (Update setup). ${infoTip("It keeps people at its screen or on its network out; anyone who can run wjtest here can still log in, with wjtest's SSH key.")}</p>`;
  const r = await dialog(`${name}: sign-in`, body, {
    submit: "Save", cls: "pwdlg",
    onOpen: (dlg) => {
      wirePw(dlg);
      dlg.addEventListener("change", (ev) => {
        if (ev.target.name === "mode") dlg.querySelector(".pwown").hidden = ev.target.value !== "own";
      });
      dlg.querySelector("[data-pwreveal]")?.addEventListener("click", (ev) => {
        const v = dlg.querySelector("[data-pwval]");
        const shown = ev.target.textContent === "Hide";
        v.textContent = shown ? "•".repeat(Math.min(v.dataset.pwval.length, 12)) : v.dataset.pwval;
        ev.target.textContent = shown ? "Show" : "Hide";
      });
    },
  });
  if (!r) return;
  if (r.mode === info.mode && !(r.mode === "own" && r.password !== info.next)) return;
  try {
    const out = await api(url, { method: "PUT", body: { mode: r.mode, ...(r.mode === "own" ? { password: r.password } : {}) } });
    toast(out.pending ? `${name}: Update setup applies its new password (minutes; its base stays)` : `${name}: its password is unchanged`);
  } catch (e) { toast(e.message, true); }
}
