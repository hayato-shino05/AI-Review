/* feature/keys.js — split from app.js */
"use strict";

/* ---------- keyboard shortcuts ---------- */
const SECTION_KEYS = { "1": "overview", "2": "reviews", "3": "stats", "4": "eval",
                       "5": "benchmark", "6": "wiki", "7": "scan", "8": "logs", "9": "settings" };
const G_KEYS = { o: "overview", r: "reviews", s: "stats", e: "eval",
                 b: "benchmark", w: "wiki", c: "scan", l: "logs", t: "settings" };
let _gPending = false, _gTimer = null;

function goSection(name) {
  if (titles[name]) location.hash = "#/" + name;
}

let _kbd = null;
function ensureKbd() {
  if (_kbd) return _kbd;
  const wrap = document.createElement("div");
  wrap.className = "pal-wrap kbd-wrap"; wrap.hidden = true;
  wrap.innerHTML = `<div class="pal kbd" role="dialog" aria-modal="true">
    <div class="kbd-head"></div>
    <div class="kbd-list"></div></div>`;
  document.body.appendChild(wrap);
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) closeKbd(); });
  _kbd = { wrap, head: wrap.querySelector(".kbd-head"), list: wrap.querySelector(".kbd-list") };
  return _kbd;
}
function kbdRows() {
  const palQuickKey = "kbd.pal_quick", scanNavKey = "kbd.scan_nav";
  return [
    ["⌘K / Ctrl K", t("pal.open")],
    ["?", t("kbd.help_toggle")],
    ["/", t("kbd.filter_focus")],
    ["1 – 9", t("kbd.tabs")],
    ["G + letter", t("kbd.go")],
    ["J / K + Enter", t("kbd.inbox_nav")],
    ["1 – 9 (palette)", I18N.en[palQuickKey] ? t(palQuickKey) : "Command palette — pick item 1–9 when the input is empty"],
    ["← / → (scan)", I18N.en[scanNavKey] ? t(scanNavKey) : "Scan drawer — previous / next finding"],
    ["R", t("act.refresh")],
    ["Esc", t("kbd.close")],
  ];
}
function openKbd() {
  const k = ensureKbd();
  k.head.textContent = t("kbd.title");
  k.list.innerHTML = kbdRows().map(([keys, label]) =>
    `<div class="kbd-row"><span class="kbd-keys mono">${esc(keys)}</span><span class="kbd-label">${esc(label)}</span></div>`).join("");
  k.wrap.hidden = false;
}
function closeKbd() { if (_kbd) _kbd.wrap.hidden = true; }
function toggleKbd() {
  if (_kbd && !_kbd.wrap.hidden) closeKbd(); else openKbd();
}
$("#kbd-btn")?.addEventListener("click", toggleKbd);
