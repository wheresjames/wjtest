// wjtest's web UI: groups (wjtest group): a group's containers as one entry. (ui/app.js loads the modules.)
import { esc } from "./helpers.js";
import { badge, copyCmd, whereLink } from "./screentools.js";
import { sico } from "./machines.js";
import { groupChip } from "./networks.js";

// A group's container is wjtest-group-<id>-<part>: the id is the group's name, on another computer
// than the one it was started from <name>.<that computer>; the part node1..., test or gateway
// (run/grouppart.py's member()).
const MEMBER = /^wjtest-group-([a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)?)-(node\d+|test|gateway)$/;
// A named network's switch (run/netpart.py's switch_name()).
const SWITCH = /^wjtest-net-([a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)?)-switch$/;
export function groupMember(name) {
  const m = MEMBER.exec(name || "");
  return m && { id: m[1], part: m[2], n: m[2].startsWith("node") ? Number(m[2].slice(4)) : Infinity };
}
// Containers ({name, up, ...}) told apart: rest, those of no group; groups: [{id, name, from (the computer
// that started it, "": this one), all (its containers, nodes first, by number), nodes, up (nodes)}].
export function apart(list) {
  const rest = [], by = new Map();
  for (const x of list) {
    const m = groupMember(x.name);
    if (!m) { rest.push(x); continue; }
    if (!by.has(m.id)) by.set(m.id, []);
    by.get(m.id).push({ x, m });
  }
  const groups = [...by].map(([id, l]) => {
    l.sort((a, b) => a.m.n - b.m.n || a.m.part.localeCompare(b.m.part));
    const [name, from = ""] = id.split(".");
    const nodes = l.filter((y) => y.m.n !== Infinity).map((y) => y.x);
    return { id, name, from, all: l.map((y) => y.x), nodes, up: nodes.filter((x) => x.up).length };
  }).sort((a, b) => a.id.localeCompare(b.id));
  return { rest, groups };
}
export const groupNodes = (g) => (g.up === g.nodes.length ? `${g.up} node${g.up === 1 ? "" : "s"}` : `${g.up} of ${g.nodes.length} nodes`);
// A group's node is started, stopped and removed by its group, which knows of it then (its faults, its
// test, its way to the others): its command to copy, in place of a container's buttons ("" for any other's).
const hint = (of, from, label, cmd) => `<span class="muted asmall">${esc(of)}${from ? ` from ${esc(from)}` : ""}</span> ${copyCmd(label, cmd)}`;
export function groupHint(name) {
  const net = SWITCH.exec(name || "");
  if (net) {
    const [n, from] = net[1].split(".");
    return hint(`network ${n}`, from, "Copy removal command", `wjtest network down ${n}`);
  }
  const m = groupMember(name);
  if (!m) return "";
  const [group, from] = m.id.split(".");
  return m.n === Infinity ? hint(`group ${group}`, from, "Copy removal command", `wjtest group down ${group}`)
    : hint(`group ${group}`, from, "Copy stop command", `wjtest group stop ${group}/${m.n}`);
}
const facts = (g) => {
  const x = g.nodes.find((y) => y.up) || g.all[0];
  return [groupNodes(g), g.from ? `from ${esc(g.from)}` : "", `up ${esc(String(x.since || "").replace(/ ago$/, ""))}`].filter(Boolean).join(" · ");
};
// A group on a computer (w), folded to a line: unfolded, a link to each of its containers. Which are
// unfolded lasts as long as the page: a drawing again keeps them.
const unfolded = new Set();
export function groupFold(w, g) {
  const key = `${w}|${g.id}`;
  const part = (x) => `<a class="cgpart${x.up ? "" : " off"}" href="${whereLink(w, `running/container/${encodeURIComponent(x.name)}`)}" title="${esc(x.name)}: ${x.up ? "running" : "stopped"}">${esc(groupMember(x.name).part)}</a>`;
  return `<details class="cgroupline" data-group="${esc(key)}"${unfolded.has(key) ? " open" : ""}>
    <summary>${sico("docker")}${badge("group", "live")}<strong>${esc(g.name)}</strong>${groupChip(w, g)}<span class="muted" data-groupfacts>${facts(g)}</span></summary>
    <div class="cgparts">${g.all.map(part).join("")}</div></details>`;
}
export function groupFactsAgain(root, w, g) {
  const el = root.querySelector(`[data-group="${CSS.escape(`${w}|${g.id}`)}"] [data-groupfacts]`);
  if (el) el.innerHTML = facts(g);
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  document.addEventListener("toggle", (ev) => {              // it doesn't bubble: caught on the way down
    const key = ev.target.dataset?.group;
    if (key) unfolded[ev.target.open ? "add" : "delete"](key);
  }, true);
}
