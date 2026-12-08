/* feature/stream.js — split from app.js */
"use strict";

/* ---------- Stream ---------- */
function renderLogs() {
  view.innerHTML = head(t("page.logs"), t("page.logs.note")) +
    `<div class="stream">
      <div class="stream-bar">
        <input id="log-filter" type="search" placeholder="${esc(t("lg.filter_ph"))}" aria-label="${esc(t("lg.filter_aria"))}" title="${esc(t("tip.log_filter"))}">
        <label title="${esc(t("tip.autoscroll"))}"><input type="checkbox" id="log-autoscroll" checked> ${t("lg.follow")}</label>
        <button class="btn btn-ghost btn-sm" id="log-pause" title="${esc(t("tip.log_pause"))}">${morphSvg(logPaused ? MORPH.play : MORPH.pause)}<span>${t(logPaused ? "lg.resume" : "lg.pause")}</span></button>
        <div class="stream-counts" id="log-counts"></div>
      </div>
      <div class="stream-body" id="log-body"><div class="faint" style="color:var(--text-3)">${t("lg.connecting")}</div></div>
    </div>`;
  $("#log-filter").oninput = applyLogFilter;
  $("#log-pause").onclick = togglePause;
  startSSE();
}

let logPaused = false, logLines = [];
function startSSE() {
  const body = $("#log-body"); if (!body) return;
  body.innerHTML = "";
  sse = new EventSource(ROOT + "api/v1/logs/stream");
  sse.onopen = () => setConn("ok");
  sse.onerror = () => setConn("err");
  sse.onmessage = (ev) => {
    sseAlive = true;
    logLines.push(ev.data);
    if (logLines.length > 2000) logLines.splice(0, logLines.length - 2000);
    appendLogLine(body, ev.data);
    updateLogCounts();
  };
}
function closeSSE() { if (sse) { sse.close(); sse = null; } sseAlive = false; }
function togglePause() {
  logPaused = !logPaused;
  const b = $("#log-pause");
  if (!b) return;
  const lbl = b.querySelector("span");
  if (lbl) lbl.textContent = t(logPaused ? "lg.resume" : "lg.pause");
  morphTo(b.querySelector(".morph-ico path"), logPaused ? MORPH.play : MORPH.pause, "snappy",
    logPaused ? MORPH.pause : MORPH.play);
}
function appendLogLine(body, text) {
  if (logPaused) return;
  const div = document.createElement("div");
  div.className = "log-line";
  const m = text.match(/\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b/);
  div.innerHTML = m
    ? `<span class="lv lv-${m[1]}">${m[1]}</span>${esc(text.slice(0, m.index))}${esc(text.slice(m.index + m[1].length))}`
    : esc(text);
  body.appendChild(div);
  while (body.children.length > 1500) body.removeChild(body.firstChild);
  if ($("#log-autoscroll")?.checked !== false) body.scrollTop = body.scrollHeight;
  applyLogFilter();
}
function applyLogFilter() {
  const q = ($("#log-filter")?.value || "").toLowerCase();
  document.querySelectorAll("#log-body .log-line").forEach(el => {
    el.classList.toggle("filtered-out", q && !el.textContent.toLowerCase().includes(q));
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
