/* feature/palette.js — split from app.js */
"use strict";

/* ---------- command palette (⌘K) ---------- */
let _pal = null, _palItems = [], _palSel = 0;

function paletteItems() {
  const items = [];
  for (const k of ["overview", "reviews", "stats", "eval", "benchmark", "wiki", "scan", "logs", "settings"])
    items.push({ label: t("nav." + k), hint: "#/" + k, run: () => { location.hash = "#/" + k; } });
  items.push({ label: t("act.refresh"), hint: "R", run: () => route() });
  items.push({ label: t("act.lang"), hint: lang.toUpperCase(),
    run: () => { const s = $("#lang"); s.value = lang === "en" ? "vi" : "en"; s.dispatchEvent(new Event("change")); } });
  items.push({ label: t("act.retrigger_all"), hint: "", run: retriggerAllInbox });
  items.push({ label: t("kbd.help"), hint: "?", run: toggleKbd });
  for (const g of _rvInbox.slice(0, 30))
    items.push({ label: `${g.repo} #${g.pr}`, hint: "PR", run: () => { location.hash = rvHref(g.repo, g.pr); } });
  return items;
}
function fuzzyScore(q, s) {
  q = q.toLowerCase(); s = String(s).toLowerCase();
  let i = 0, score = 0;
  for (const ch of s) {
    if (ch === q[i]) { score += i === 0 ? 3 : 1; i++; if (i >= q.length) return score; }
  }
  return -1;
}
function ensurePalette() {
  if (_pal) return _pal;
  const wrap = document.createElement("div");
  wrap.className = "pal-wrap"; wrap.hidden = true;
  wrap.innerHTML = `<div class="pal" role="dialog" aria-modal="true">
    <input class="pal-input" type="text" autocomplete="off" spellcheck="false">
    <div class="pal-list" role="listbox"></div>
    <div class="pal-foot"></div></div>`;
  document.body.appendChild(wrap);
  const input = wrap.querySelector(".pal-input");
  input.addEventListener("input", renderPalList);
  input.addEventListener("keydown", onPalKey);
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) closePalette(); });
  _pal = { wrap, input, list: wrap.querySelector(".pal-list"), foot: wrap.querySelector(".pal-foot") };
  return _pal;
}
function openPalette() {
  const p = ensurePalette();
  p.input.placeholder = t("pal.ph");
  p.input.setAttribute("aria-label", t("pal.open"));
  p.foot.textContent = t("pal.hint");
  p.wrap.hidden = false;
  _palItems = paletteItems(); _palSel = 0;
  p.input.value = "";
  renderPalList();
  setTimeout(() => p.input.focus(), 0);
}
function closePalette() { if (_pal) _pal.wrap.hidden = true; }
function renderPalList() {
  const p = _pal; if (!p) return;
  const q = p.input.value.trim();
  let items = _palItems.map((it, idx) => ({ it, idx, s: fuzzyScore(q, it.label + " " + it.hint) }));
  items = q ? items.filter(x => x.s >= 0).sort((a, b) => b.s - a.s || a.idx - b.idx) : items;
  items = items.slice(0, 12);
  if (_palSel >= items.length) _palSel = Math.max(0, items.length - 1);
  p.list.innerHTML = items.length ? items.map((x, i) =>
    `<div class="pal-item${i === _palSel ? " sel" : ""}" role="option" data-i="${i}">
      <span class="pal-label">${esc(x.it.label)}</span>
      <span class="pal-hint mono">${esc(x.it.hint)}</span></div>`).join("")
    : `<div class="pal-empty">${esc(t("pal.empty"))}</div>`;
  p.list._items = items;
  p.list.querySelectorAll(".pal-item").forEach(el =>
    el.addEventListener("mousedown", (e) => { e.preventDefault(); runPalItem(el.dataset.i); }));
}
function runPalItem(i) {
  const it = _pal && _pal.list._items && _pal.list._items[i];
  if (!it) return;
  closePalette();
  it.it.run();
}
function onPalKey(e) {
  const items = (_pal && _pal.list._items) || [];
  if (e.key === "ArrowDown") { e.preventDefault(); _palSel = Math.min(items.length - 1, _palSel + 1); renderPalList(); }
  else if (e.key === "ArrowUp") { e.preventDefault(); _palSel = Math.max(0, _palSel - 1); renderPalList(); }
  else if (e.key === "Enter") { e.preventDefault(); runPalItem(_palSel); }
  else if (e.key === "Escape") { e.preventDefault(); closePalette(); }
}
$("#palette-btn")?.addEventListener("click", openPalette);
