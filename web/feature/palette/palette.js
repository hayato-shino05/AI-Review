/* feature/palette.js — split from app.js */
"use strict";

/* ---------- command palette (⌘K) ---------- */
let _pal = null, _palItems = [], _palSel = 0;

/* Groups ship in tmp/i18n-keys-misc.txt until merged into i18n.js; the
   English fallback keeps headers readable in the meantime. */
const PAL_GROUP_FALLBACK = { goto: "Go to", actions: "Actions", prs: "Recent PRs" };
const palGroup = (k) => (I18N.en && I18N.en["pal.group." + k] != null)
  ? t("pal.group." + k) : (PAL_GROUP_FALLBACK[k] || k);

function paletteItems() {
  const items = [];
  for (const k of ["overview", "reviews", "stats", "eval", "benchmark", "wiki", "scan", "logs", "settings"])
    items.push({ group: "goto", label: t("nav." + k), hint: "#/" + k, run: () => { location.hash = "#/" + k; } });
  items.push({ group: "actions", label: t("act.refresh"), hint: "R", run: () => route() });
  items.push({ group: "actions", label: t("act.lang"), hint: lang.toUpperCase(),
    run: () => { const s = $("#lang"); s.value = lang === "en" ? "vi" : "en"; s.dispatchEvent(new Event("change")); } });
  items.push({ group: "actions", label: t("act.retrigger_all"), hint: "", run: retriggerAllInbox });
  items.push({ group: "actions", label: t("kbd.help"), hint: "?", run: toggleKbd });
  for (const g of _rvInbox.slice(0, 30))
    items.push({ group: "prs", label: `${g.repo} #${g.pr}`, hint: "PR", run: () => { location.hash = rvHref(g.repo, g.pr); } });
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
    <div class="pal-search">
      <svg class="pal-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
        stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
      <input class="pal-input" type="text" autocomplete="off" spellcheck="false">
    </div>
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
  if (!items.length) {
    p.list.innerHTML = `<div class="pal-empty">${esc(t("pal.empty"))}</div>`;
    p.list._items = items;
    return;
  }
  if (!q) {
    // Group headers only on the unfiltered list; a query keeps the flat
    // score-ranked order so ArrowUp/Down matches what is on screen.
    const groups = { goto: [], actions: [], prs: [] };
    items.forEach((x, i) => (groups[x.it.group] || groups.goto).push({ x, i }));
    p.list.innerHTML = Object.entries(groups).filter(([, g]) => g.length).map(([k, g]) => {
      const label = palGroup(k);
      return `<div class="pal-group" role="group" aria-label="${esc(label)}">` +
        `<div class="pal-group-h" aria-hidden="true">${esc(label)}</div>` +
        g.map(({ x, i }) =>
          `<div class="pal-item${i === _palSel ? " sel" : ""}" role="option" data-i="${i}"
            aria-selected="${i === _palSel ? "true" : "false"}">
            ${i < 9 ? `<span class="pal-num mono">${i + 1}</span>` : ""}
            <span class="pal-label">${esc(x.it.label)}</span>
            <span class="pal-hint mono">${esc(x.it.hint)}</span></div>`).join("") +
        `</div>`;
    }).join("");
  } else {
    p.list.innerHTML = items.map((x, i) =>
      `<div class="pal-item${i === _palSel ? " sel" : ""}" role="option" data-i="${i}"
        aria-selected="${i === _palSel ? "true" : "false"}">
        <span class="pal-label">${esc(x.it.label)}</span>
        <span class="pal-hint mono">${esc(x.it.hint)}</span></div>`).join("");
  }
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
  // Esc stays in chrome.js so the overlay stack order (drawer → palette → help) holds.
  else if (_pal && _pal.input.value === "" && /^[1-9]$/.test(e.key) && items[+e.key - 1]) {
    e.preventDefault(); runPalItem(+e.key - 1);
  }
}
$("#palette-btn")?.addEventListener("click", openPalette);
