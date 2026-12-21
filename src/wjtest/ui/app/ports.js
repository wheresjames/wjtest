// wjtest's web UI: a VM's or container's page's Ports tab (daemon/ports.py). (ui/app.js loads the modules.)
import { lanUi, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, warnTip } from "./screentools.js";
import { tabCtx } from "./runningtabs.js";

const STATE = { open: ["open", "ok"], opening: ["opening", "run"], failed: ["failed", "bad"], stopped: ["stopped", ""], unreachable: ["unreachable", "bad"], off: ["off", ""] };
const SHARED = `<p>Everyone on this computer's networks can connect to the open ports, without a password.</p>
  <p>On a device paired with this web UI, open them with http, not https: over https its browser sends this address's pairing to the program too.</p>`;

// Its ports on this computer (another computer's VM: on this one too): each turned on and off,
// new ones typed in or picked from what listens in it. at: its API path; what: VM or container.
export async function portsPane(at, what, el) {
  const p = `${at}/ports`;
  const pane = el.closest(".pane");
  let x = null, found = null, why = "", busy = false, asked = 0;
  // Drawn once: what's typed stays while the lists around it are read again.
  el.innerHTML = `<div class="row portbar"><form class="row" data-portform>
      <label>Port in the ${what} <input name="port" class="text" inputmode="numeric" size="6" autocomplete="off" placeholder="8080"></label>
      <label>On this computer <input name="host" class="text" inputmode="numeric" size="6" autocomplete="off" placeholder="same"></label>
      <button class="primary">Open port</button></form><div class="spacer"></div>
      <span data-portwall></span><label class="switch"><input type="checkbox" data-portnet><span class="track"></span><span>Share on the network</span></label>${warnTip(SHARED, "about sharing")}</div>
    <div data-portlist></div><div data-portfound></div>`;
  const $ = (s) => el.querySelector(s);
  // Where a browser on this device reaches it: a device paired over the network has another 127.0.0.1.
  const url = (q) => (!lanUi() ? `http://127.0.0.1:${q.host}` : x.network && !q.fixed ? `http://${location.hostname}:${q.host}` : "");
  const draw = () => {
    if (!x || !el.isConnected) return;
    const up = x.ports.filter((q) => q.state === "open").length, bad = x.ports.some((q) => q.state === "failed");
    const dot = document.querySelector('#tabbar [data-tab="ports"] .tdot');
    if (dot) { dot.className = `tdot ${bad ? "bad" : up ? (x.network ? "warn" : "ok") : ""}`; dot.title = up ? `${up} open${x.network ? ", shared on the network" : ""}` : "No port open"; }
    $("[data-portnet]").checked = x.network;
    $("[data-portwall]").innerHTML = x.firewall ? `<span title="Other computers reach only the ports this firewall allows">${badge(`${x.firewall} active`, "warn")}</span>` : "";
    const who = (q) => { const f = found?.find((y) => y.port === q.port); return !found ? "" : f ? esc(f.program) : '<span class="muted">nothing listens</span>'; };
    const at = (q) => `${x.network && !q.fixed ? x.address || "*" : "127.0.0.1"}:${q.host}`;
    const row = (q) => {
      const [l, c] = STATE[q.state] || [q.state, ""], u = q.fixed ? x.running : q.state === "open";
      return `<tr><td>${q.fixed ? "" : `<label class="switch" title="${q.on ? "Close it" : "Open it"}"><input type="checkbox" data-porton="${q.port}"${q.on ? " checked" : ""}><span class="track"></span></label>`}</td>
        <td class="mono">${q.port}</td><td>${who(q)}</td><td class="mono">${esc(at(q))}</td>
        <td>${q.fixed ? '<span class="muted">set at its start</span>' : `${badge(l, c)}${q.why ? ` <span class="muted">${esc(q.why)}</span>` : ""}`}</td>
        <td class="acts"><div class="row">${u && url(q) ? `<a class="btnlike" href="${esc(url(q))}" target="_blank" rel="noopener noreferrer">Open</a>` : ""}${btn("Copy", { copy: at(q) })}${q.fixed ? "" : btn("Remove", { portrm: q.port })}</div></td></tr>`;
    };
    const rows = [...x.ports, ...x.fixed.map((q) => ({ ...q, fixed: true }))];
    $("[data-portlist]").innerHTML = rows.length ? `<table class="df-table ports"><thead><tr><th></th><th>In the ${what}</th><th>Program</th><th>On this computer</th><th></th><th></th></tr></thead>
      <tbody>${rows.map(row).join("")}</tbody></table>` : '<p class="muted">No ports opened.</p>';
    const more = (found || []).filter((f) => !f.system && !rows.some((q) => q.port === f.port));
    $("[data-portfound]").innerHTML = why ? `<p class="muted">${esc(why)}</p>` : more.length ? `<h3>Listening in the ${what}</h3><div class="row portfound">${more.map((f) =>
      btn(`${f.port}${f.program ? ` ${f.program}` : ""}`, { portadd: f.port, title: "Open it on this computer" })).join("")}</div>` : "";
  };
  const send = async (path, method, body) => {
    busy = true;
    let ok = true;
    try { x = await api(`${p}${path}`, { method, body }); } catch (e) { ok = false; toast(e.message, true); }
    busy = false;
    draw();                                  // refused: the switches as they are
    return ok;
  };
  el.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.target, port = f.port.value.trim();
    if (port && await send("", "POST", { port, host: f.host.value.trim() || null })) f.reset();
  });
  el.addEventListener("change", (ev) => {
    const d = ev.target.dataset;
    if (d.portnet !== undefined) send("/network", "PUT", { on: ev.target.checked });
    if (d.porton) send(`/${d.porton}`, "PATCH", { on: ev.target.checked });
  });
  el.addEventListener("click", (ev) => {
    const d = ev.target.closest("button")?.dataset || {};
    if (d.portrm) send(`/${d.portrm}`, "DELETE");
    if (d.portadd) send("", "POST", { port: d.portadd });
  });
  const look = async () => {                 // over SSH: every 10 s while the tab shows
    if (!x?.running) { found = null; why = ""; return; }
    if (Date.now() - asked < 10000) return;
    asked = Infinity;                        // one at a time
    try { found = await api(`${p}/listening`, { quiet: true }); why = ""; } catch (e) { found = null; why = e.message; }
    asked = Date.now();
    draw();
  };
  const tab = state.ctx;                     // a Running tab's page: hidden, it waits, then goes on
  let n = 0;
  const tick = async () => {
    if (!el.isConnected) {
      if (tab && tabCtx.get(tab.key) === tab && !tab.stale) setTimeout(tick, 2000);
      return;
    }
    // Not shown: now and then, for the tab's dot.
    if (!busy && (!pane.hidden || n % 5 === 0)) {
      try {
        const y = await api(p, { quiet: true });
        if (!busy) { x = y; draw(); }
        if (!pane.hidden) look();
      } catch (e) { $("[data-portlist]").innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    }
    n += 1;
    setTimeout(tick, 2000);
  };
  tick();
}
