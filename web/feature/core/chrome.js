/* feature/chrome.js — split from app.js */
"use strict";

/* ---------- chrome ---------- */
function tickClock() { const el = $("#clock"); if (el) el.textContent = new Date().toLocaleTimeString([], { hour12: false }); }
function refreshView() {
  route();
  flashIcon($("#refresh .morph-ico path"), MORPH.refresh, 800);
}
$("#refresh").onclick = refreshView;
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && (e.key === "k" || e.key === "K")) {
    e.preventDefault();
    if (_pal && !_pal.wrap.hidden) closePalette(); else openPalette();
    return;
  }
  const palOpen = _pal && !_pal.wrap.hidden;
  const kbdOpen = _kbd && !_kbd.wrap.hidden;
  const scanOpen = !!document.querySelector(".sc-detail");
  if (e.key === "Escape") {
    if (scanOpen) scanCloseDetail();
    else if (palOpen) closePalette();
    else if (kbdOpen) closeKbd();
    return;
  }
  if (palOpen) return;                       // palette owns the keyboard
  if (kbdOpen) { if (e.key === "?") toggleKbd(); return; }
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  const inField = /input|textarea|select/i.test(tag);
  if (_gPending) {
    _gPending = false; clearTimeout(_gTimer);
    const dest = inField ? null : G_KEYS[String(e.key).toLowerCase()];
    if (dest) { e.preventDefault(); goSection(dest); return; }
  }
  if (inField || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "?") { e.preventDefault(); toggleKbd(); return; }
  if (e.key === "/") {
    const f = document.getElementById("rv-filter") || document.getElementById("log-filter");
    if (f) { e.preventDefault(); f.focus(); f.select && f.select(); }
    return;
  }
  if (rvInboxActive() && (e.key === "j" || e.key === "k" || e.key === "Enter")) {
    if (e.key === "Enter") {
      // Don't steal Enter from a focused control (retrigger button, link…).
      const ae = document.activeElement;
      const interactive = ae && /^(BUTTON|A|SUMMARY|SELECT|TEXTAREA)$/.test(ae.tagName);
      if (interactive || (ae && ae.isContentEditable)) return;
      e.preventDefault();
      if (_rvFocus >= 0) rvOpenFocused();
    } else {
      e.preventDefault();
      rvMoveFocus(e.key === "j" ? 1 : -1);
    }
    return;
  }
  if (SECTION_KEYS[e.key]) { e.preventDefault(); goSection(SECTION_KEYS[e.key]); return; }
  if (e.key === "g" || e.key === "G") {
    _gPending = true;
    clearTimeout(_gTimer);
    _gTimer = setTimeout(() => { _gPending = false; }, 900);
    return;
  }
  if (e.key === "r" || e.key === "R") refreshView();
});
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-err-retry]");
  if (btn) { e.preventDefault(); refreshView(); }
});
