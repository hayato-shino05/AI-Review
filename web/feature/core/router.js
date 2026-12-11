/* feature/core/router.js — split from app.js */
"use strict";

/* ---------- router ---------- */
function route() {
  const raw = location.hash.replace("#/", "") || "overview";
  const [pathPart, qs] = raw.split("?");
  const seg = pathPart.split("/");
  let name = seg[0];
  const params = new URLSearchParams(qs || "");
  let detail = null, wikiRepo = null;
  if (name === "reviews" && seg.length >= 3 && seg[seg.length - 1]) {
    const pr = seg[seg.length - 1];
    const repoRaw = seg.slice(1, -1).join("/");
    try { detail = { repo: decodeURIComponent(repoRaw), pr }; }
    catch (e) { detail = { repo: repoRaw, pr }; }
  }
  if (name === "wiki" && seg.length >= 2 && seg.slice(1).join("/")) {
    const repoRaw = seg.slice(1).join("/");
    try { wikiRepo = decodeURIComponent(repoRaw); }
    catch (e) { wikiRepo = repoRaw; }
  }
  if (name === "stats") name = "overview";   // Stats merged into Now; old hash redirects
  if (!titles[name]) name = "overview";
  applyChrome();
  document.querySelectorAll(".nav a").forEach(a =>
    a.classList.toggle("active", a.dataset.route === name));
  clearInterval(pollTimer); clearInterval(tickTimer); pollTimer = tickTimer = null;
  clearInterval(_evalJobTimer); _evalJobTimer = null;
  _resumePoll = null;
  closeSSE();
  if (detail) { renderReviewDetail(detail.repo, detail.pr); return; }
  if (wikiRepo) { renderWikiDetail(wikiRepo); return; }
  ({ overview: renderOverview, reviews: () => renderReviews(params),
     eval: renderEval, benchmark: renderBenchmark, wiki: renderWiki, scan: renderScan,
     logs: renderLogs, settings: renderSettings })[name]();
}
window.addEventListener("hashchange", route);
