/* feature/events.js — split from app.js */
"use strict";

/* ---------- dashboard events (queue-change SSE) ----------
   /api/dashboard/events emits "queue" whenever the dispatch queue mutates;
   poke the active view's loader instead of waiting out the poll interval.
   Auxiliary stream: errors stay silent (polls remain the fallback). */
let _dashSSE = null, _dashPokeTimer = null;
function startDashEvents() {
  if (_dashSSE) return;
  try {
    _dashSSE = new EventSource(API + "/events");
    _dashSSE.addEventListener("queue", () => {
      clearTimeout(_dashPokeTimer);
      _dashPokeTimer = setTimeout(() => {
        if (document.getElementById("ov-queue")) loadOverviewData();
        else if (document.getElementById("rv-inbox")) loadReviews();
      }, 400);
    });
  } catch (e) { _dashSSE = null; }
}
