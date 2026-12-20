// wjtest's web UI: an Add page's cards in steps, as the Start page's: a tab per step, Back /
// Next, the page's own buttons (Add only, Add and build) in the bar. The cards are drawn as
// before and wired; then moved into the steps, every step kept in the page (hidden but one), so
// every field is there when the page's buttons read them. (ui/app.js loads the modules.)
import { esc } from "./helpers.js";

// Each page's step, by its title, across redraws (a blueprint picked, a field changed).
const current = {};
// A card that goes with the one before it (Base: its desktop's; one without a title), or after it
// (Alias: the machine's).
const WITH_PREV = new Set(["Base"]);
const WITH_NEXT = new Set(["Alias"]);

const titleOf = (card) => card.querySelector(".ahead h2")?.textContent.trim() || "";

export function addSteps(root, page) {
  if (!root) return;
  const cards = [...root.children].filter((el) => el.classList.contains("acard"));
  const groups = [];
  let carry = [];
  cards.forEach((card, i) => {
    const t = titleOf(card);
    if ((!t || WITH_PREV.has(t)) && groups.length) { groups[groups.length - 1].cards.push(card); return; }
    if (WITH_NEXT.has(t) && i < cards.length - 1) { carry.push(card); return; }
    groups.push({ title: t, cards: [...carry, card] });
    carry = [];
  });
  if (!groups.length) return;
  const at = Math.max(0, groups.findIndex((g) => g.title === current[page]));
  const foot = root.querySelector(":scope > .afoot");
  root.classList.add("startpage", "steppage");
  const head = document.createElement("div");
  head.innerHTML = `<div class="sttabrow"><nav class="ptabs sttabs" role="tablist" aria-label="Steps">${groups.map((g, i) =>
    `<button type="button" role="tab" data-addstep="${i}"${g.cards.every((c) => c.classList.contains("adim")) ? ' disabled title="once the steps before it are done"' : ""}>
      <span class="anum">${i + 1}</span><span>${esc(g.title)}</span></button>`).join("")}</nav><div class="stbar"></div></div>
    <div class="stmsgline"><span class="muted st-msg"></span><span class="stnav"><button type="button" data-addstep="back">← Back</button>
      <button type="button" class="primary" data-addstep="next">Next →</button></span></div>`;
  const bar = head.querySelector(".stbar"), msg = head.querySelector(".st-msg");
  if (foot) {
    bar.append(...(foot.querySelector(".afootbtns")?.childNodes || []));
    msg.append(...(foot.querySelector(".afootinfo")?.childNodes || []));
    foot.remove();
  }
  const panes = groups.map((g) => {
    const pane = document.createElement("div");
    pane.className = "stpane";
    pane.append(...g.cards);
    return pane;
  });
  root.prepend(...head.children);
  root.append(...panes);
  const show = (i) => {
    current[page] = groups[i].title;
    panes.forEach((p, k) => { p.hidden = k !== i; });
    root.querySelectorAll(".sttabs [data-addstep]").forEach((b, k) => { b.classList.toggle("on", k === i); b.setAttribute("aria-selected", String(k === i)); });
    const back = root.querySelector('[data-addstep="back"]'), next = root.querySelector('[data-addstep="next"]');
    back.disabled = i === 0;
    const after = root.querySelector(`.sttabs [data-addstep="${i + 1}"]`);
    next.hidden = !after;
    next.disabled = !after || after.disabled;
    if (after) next.title = groups[i + 1].title;
  };
  show(at);
  root.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-addstep]");
    if (!b || b.disabled || !root.contains(b)) return;
    ev.stopPropagation();
    const i = groups.findIndex((g) => g.title === current[page]);
    const to = b.dataset.addstep === "back" ? i - 1 : b.dataset.addstep === "next" ? i + 1 : Number(b.dataset.addstep);
    if (to >= 0 && to < groups.length) { show(to); window.scrollTo({ top: 0 }); }
  });
}
