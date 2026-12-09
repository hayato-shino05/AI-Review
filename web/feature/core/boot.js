/* feature/boot.js — split from app.js */
"use strict";

/* Shino Review ops console — vanilla JS, no dependencies. */
"use strict";

// Deploy-prefix aware: when served under a reverse-proxy path (e.g. /ai-review/),
// the script URL is <prefix>/dashboard/app.js — derive the prefix from it so all
// API/EventSource calls stay under the same mount. Defaults to "/" unchanged.
const ROOT = (() => {
  const s = document.currentScript && document.currentScript.src;
  if (!s) return "/";
  const i = s.indexOf("/dashboard/");
  return i >= 0 ? s.slice(0, i + 1) : "/";
})();
const API = ROOT + "api/dashboard";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const titles = { overview: 1, reviews: 1, stats: 1, eval: 1, benchmark: 1, wiki: 1, scan: 1, logs: 1, settings: 1 };

/* ---------- morphicons (lazy, optional) ---------- */
// Vendored ESM copy under web/vendor/morphicons — imported on first use (or
// idle) so a missing/offline module never breaks the UI; icons then stay as
// the static `d` rendered in markup.
const MORPH = {
  copy: "M10 8h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H10a2 2 0 0 1-2-2V10a2 2 0 0 1 2-2zM4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2",
  prompt: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M16 13H8M16 17H8M10 9H8",
  check: "M20 6 9 17l-5-5",
  pause: "M9 5v14M15 5v14",
  play: "m6 4 14 8-14 8V4z",
  refresh: "M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6",
};
let _morphMod = null, _morphLoad = null;
function loadMorphs() {
  if (_morphMod) return Promise.resolve(_morphMod);
  if (!_morphLoad)
    _morphLoad = import(ROOT + "dashboard/vendor/morphicons/dom.js")
      .then(m => (_morphMod = m)).catch(() => null);
  return _morphLoad;
}
const _morphs = new WeakMap(); // SVGPathElement -> { morph, icon }
// restIcon = the icon the path currently displays; used to seed the first
// createMorph so the first morphTo still animates from it.
function morphTo(pathEl, icon, spring, restIcon) {
  if (!pathEl) return;
  loadMorphs().then(mod => {
    if (!mod) { pathEl.setAttribute("d", icon); return; }
    if (!pathEl.isConnected) return;
    let e = _morphs.get(pathEl);
    if (!e) {
      const rest = restIcon || icon;
      e = { icon: rest, morph: mod.createMorph(pathEl, rest, { reducedMotion: "user" }) };
      _morphs.set(pathEl, e);
    }
    if (e.icon !== icon) { e.morph.morphTo(icon, spring || "snappy"); e.icon = icon; }
  }).catch(() => {});
}
function flashIcon(pathEl, baseIcon, ms = 1200) {
  if (!pathEl) return;
  morphTo(pathEl, MORPH.check, "snappy", baseIcon);
  clearTimeout(pathEl._morphT);
  pathEl._morphT = setTimeout(() => morphTo(pathEl, baseIcon, "snappy", MORPH.check), ms);
}
function morphSvg(d) {
  return `<svg class="morph-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
}
if (window.requestIdleCallback) requestIdleCallback(() => loadMorphs(), { timeout: 5000 });
else setTimeout(loadMorphs, 4000);
