/* feature/stream.js — split from app.js */
"use strict";

/* ---------- Stream ---------- */
function renderLogs() {
  view.innerHTML = head(t("page.logs"), t("page.logs.note")) +
    `<div class="stream">
      <div class="stream-bar">
        <input id="log-filter" type="search" placeholder="${esc(t("lg.filter_ph"))}" aria-label="${esc(t("lg.filter_aria"))}" title="${esc(t("tip.log_filter"))}">
        <label class="stream-follow" title="${esc(t("tip.autoscroll"))}"><input type="checkbox" id="log-autoscroll" checked> ${t("lg.follow")}</label>
        <button class="btn btn-ghost btn-sm stream-toggle" id="log-pause" aria-pressed="false" title="${esc(t("tip.log_pause"))}">${morphSvg(logPaused ? MORPH.play : MORPH.pause)}<span>${t(logPaused ? "lg.resume" : "lg.pause")}</span></button>
        <div class="stream-counts" id="log-counts"></div>
      </div>
      <div class="stream-body" id="log-body"><div class="faint">${t("lg.connecting")}</div></div>
    </div>`;
  $("#log-filter").oninput = applyLogFilter;
  $("#log-pause").onclick = togglePause;
  startSSE();
}

let logPaused = false, logLines = [];
function startSSE() {
  const body = $("#log-body"); if (!body) return;
  body.innerHTML = "";
  _logAnchor = null;
  sse = new EventSource(ROOT + "api/v1/logs/stream");
  sse.onopen = () => setConn("ok");
  sse.onerror = () => setConn("err");
  sse.onmessage = (ev) => {
    sseAlive = true;
    logLines.push(ev.data);
    if (logLines.length > 500) logLines.splice(0, logLines.length - 500);
    appendLogLine(body, ev.data);
    updateLogCounts();
  };
}
function closeSSE() { if (sse) { sse.close(); sse = null; } sseAlive = false; }
function togglePause() {
  logPaused = !logPaused;
  const b = $("#log-pause");
  if (!b) return;
  b.setAttribute("aria-pressed", logPaused ? "true" : "false");
  const lbl = b.querySelector("span");
  if (lbl) lbl.textContent = t(logPaused ? "lg.resume" : "lg.pause");
  morphTo(b.querySelector(".morph-ico path"), logPaused ? MORPH.play : MORPH.pause, "snappy",
    logPaused ? MORPH.pause : MORPH.play);
}

/* Consecutive repeats (same level + first word) collapse into one group line
   with a ×N counter, capped at 20 repeats per group. Clicking the group
   toggles its collapsed lines. */
const LOG_GROUP_MAX = 20;
let _logAnchor = null; // line that may absorb the next repeat

function renderLogLine(text, m, level) {
  const div = document.createElement("div");
  div.className = "log-line";
  div.dataset.lvl = level;
  div.innerHTML = m
    ? `<span class="lv lv-${level}">${level}</span>${esc(text.slice(0, m.index))}${esc(text.slice(m.index + level.length))}`
    : esc(text);
  return div;
}

function appendLogLine(body, text) {
  if (logPaused) return;
  const m = text.match(/\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b/);
  const level = m ? m[1] : "";
  const prefix = (level ? text.slice(m.index + level.length) : text).trim().split(/\s+/)[0] || "";
  const vis = document.getElementById("log-autoscroll")?.checked !== false;

  if (_logAnchor && _logAnchor.dataset.lvl === level && _logAnchor.dataset.pfx === prefix
      && Number(_logAnchor.dataset.n) < LOG_GROUP_MAX) {
    const dupe = renderLogLine(text, m, level);
    dupe.classList.add("log-dupe");
    dupe.hidden = !_logAnchor.classList.contains("log-open");
    body.appendChild(dupe);
    _logAnchor._dupes.push(dupe);
    const n = Number(_logAnchor.dataset.n) + 1;
    _logAnchor.dataset.n = String(n);
    let cnt = _logAnchor.querySelector(".log-cnt");
    if (!cnt) {
      cnt = document.createElement("span");
      cnt.className = "log-cnt";
      _logAnchor.appendChild(cnt);
    }
    cnt.textContent = "×" + n;
    _logAnchor.classList.add("log-grp");
    _logAnchor.tabIndex = 0;
    _logAnchor.setAttribute("role", "button");
    _logAnchor.setAttribute("aria-expanded", _logAnchor.classList.contains("log-open") ? "true" : "false");
  } else {
    const div = renderLogLine(text, m, level);
    div.dataset.pfx = prefix;
    div.dataset.n = "1";
    div._dupes = [];
    const toggle = () => {
      if (!div.classList.contains("log-grp")) return;
      const open = div.classList.toggle("log-open");
      div.setAttribute("aria-expanded", open ? "true" : "false");
      for (const d of div._dupes) d.hidden = !open;
    };
    div.addEventListener("click", toggle);
    div.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    });
    body.appendChild(div);
    _logAnchor = div;
  }
  while (body.children.length > 1500) {
    const first = body.firstChild;
    if (first === _logAnchor) _logAnchor = null;
    body.removeChild(first);
    // Collapsed repeats sit right after their anchor; drop them together.
    if (first._dupes) for (const d of first._dupes) d.remove();
  }
  if (vis) body.scrollTop = body.scrollHeight;
  applyLogFilter();
}
function applyLogFilter() {
  const q = ($("#log-filter")?.value || "").toLowerCase();
  document.querySelectorAll("#log-body .log-line").forEach(el => {
    el.classList.toggle("filtered-out", !!q && !el.textContent.toLowerCase().includes(q));
  });
  // While filtering, surface collapsed repeats that match the query.
  document.querySelectorAll("#log-body .log-grp").forEach(anchor => {
    const open = anchor.classList.contains("log-open");
    for (const d of anchor._dupes) {
      d.hidden = !open && !(q && !d.classList.contains("filtered-out"));
    }
  });
}
function updateLogCounts() {
  const el = $("#log-counts"); if (!el) return;
  let err = 0, warn = 0;
  for (const l of logLines.slice(-500)) {
    if (/\bERROR\b|\bCRITICAL\b/.test(l)) err++;
    else if (/\bWARNING\b/.test(l)) warn++;
  }
  el.innerHTML = `<span class="c-err">${t("lg.errs", { n: err })}</span><span class="c-warn">${t("lg.warns", { n: warn })}</span><span>${t("lg.lines", { n: logLines.length })}</span>`;
}
