// wjtest's web UI: the node's management console. Plain ES modules, no
// build step. It manages images, instances, containers and leases; it never runs a project's
// tests and shows no test reports (those run from the CLI and stay in the projects).
// A remote node's pages are the same pages, through this daemon (#/@<node>/...): every API
// call goes to /api/v1/nodes/<node>/..., which this daemon forwards over mutual TLS.
export const API = "/api/v1";
export const $main = document.getElementById("main");
export const state = { info: null, view: null, timers: [], cleanup: [], where: "", base: "", events: null, eventsBase: null, orders: {},
  show: [], hide: [], ctx: null, pageEl: null };
// A link inside the node being shown.
export const link = (p) => "#/" + (state.where ? `@${encodeURIComponent(state.where)}/` : "") + p;

// The session on 127.0.0.1: a token this browser keeps for this origin (127.0.0.1 and the UI's
// port) and sends as a header, never a cookie. A cookie for 127.0.0.1 would go to every port
// there, the ones forwarded from guests too, so a web app under test would get it. Over the local
// network (lan.py) a paired device's cookie does it instead (its address isn't 127.0.0.1).
const SESSION_KEY = "wjtest.session";
export const lanUi = () => location.protocol === "https:";
export const session = {
  get() { try { return localStorage.getItem(SESSION_KEY) || ""; } catch (_) { return ""; } },
  set(t) { try { if (t) localStorage.setItem(SESSION_KEY, t); else localStorage.removeItem(SESSION_KEY); } catch (_) { /* no storage */ } },
};
export const authHeaders = () => { const t = !lanUi() && session.get(); return t ? { Authorization: `Bearer ${t}` } : {}; };
// For what can't send a header (a WebSocket, an image, a download, a link opened in a new tab):
// the address with a ticket the daemon takes once, within a minute, for that path only.
export async function ticketed(url) {
  if (lanUi() || !session.get()) return url;
  const u = new URL(url, location.href);
  const r = await fetch(`${API}/ui/ticket`, { method: "POST", headers: { ...authHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify({ path: u.pathname }) });
  if (!r.ok) return url;                          // no session: the request says so itself
  u.searchParams.set("ticket", (await r.json()).ticket);
  return u.href;
}
// A WebSocket's address on this daemon (path after /api/v1), with its ticket.
export const wsUrl = (path) => ticketed(`${lanUi() ? "wss" : "ws"}://${location.host}${API}${path}`);

// Apple's Virtualization framework's VNC server (macOS VMs; it calls itself "Virtualization")
// sends its own pixel format, blue in the low byte, whatever a viewer asks for: noVNC, which
// asks for red there, would show red and blue swapped. They're swapped back where it's drawn
// (a colour matrix on the screen's canvas; the GPU does it), for every encoding alike.
export function vncColours(rfb, target) {
  rfb.addEventListener("desktopname", (e) => {
    const bgr = e.detail.name === "Virtualization";
    if (bgr && !document.getElementById("wj-bgr")) {
      document.body.insertAdjacentHTML("beforeend",
        `<svg width="0" height="0" style="position:absolute" aria-hidden="true"><filter id="wj-bgr" color-interpolation-filters="sRGB">` +
        `<feColorMatrix type="matrix" values="0 0 1 0 0  0 1 0 0 0  1 0 0 0 0  0 0 0 1 0"/></filter></svg>`);
    }
    target.classList.toggle("vncbgr", bgr);
  });
}

export const FAMILY_NAMES = { apt: "Debian, Ubuntu", dnf: "Fedora, Alma, CentOS", zypper: "openSUSE", pacman: "Arch", apk: "Alpine" };
