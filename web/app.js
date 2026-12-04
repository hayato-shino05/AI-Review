/* AI-Review ops console — vanilla JS, no dependencies. */
"use strict";

const API = "/api/dashboard";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const titles = { overview: "Overview", reviews: "Reviews", eval: "Eval & Benchmark", logs: "Live Logs" };

let sse = null, sseAlive = false, pollTimer = null, clockTimer = null;

/* ---------- utils ---------- */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtNum = (n) => n == null ? "—" : Number(n).toLocaleString();
const fmtPct = (n) => n == null ? "—" : (n <= 1 ? (n * 100).toFixed(0) : n.toFixed(0)) + "%";
const fmtDur = (s) => {
  if (s == null) return "—";
  s = Number(s);
  if (s < 60) return s.toFixed(0) + "s";
  if (s < 3600) return (s / 60).toFixed(1) + "m";
  return (s / 3600).toFixed(1) + "h";
};
const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleTimeString() : "";
const fmtAgo = (ts) => {
  if (!ts) return "";
  const d = Date.now() / 1000 - ts;
  if (d < 60) return Math.floor(d) + "s ago";
  if (d < 3600) return Math.floor(d / 60) + "m ago";
  if (d < 86400) return Math.floor(d / 3600) + "h ago";
  return Math.floor(d / 86400) + "d ago";
};

async function api(path) {
  const r = await fetch(API + path, { headers: { Accept: "application/json" } });
  if (!r.ok) throw new Error(path + " → HTTP " + r.status);
  return r.json();
}

function toast(msg, kind = "ok") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; setTimeout(() => el.remove(), 320); }, 3400);
}

function setConn(state) {
  const pill = $("#conn-pill");
  pill.className = "conn-pill conn-" + state;
  $("#conn-text").textContent = state === "ok" ? "live" : state === "err" ? "offline" : "connecting…";
}

function skeleton(cards = 4) {
  return `<div class="grid cols-4">${"<div class='skeleton'></div>".repeat(cards)}</div>`;
}

/* ---------- router ---------- */
function route() {
  const r = (location.hash.replace("#/", "") || "overview").split("?")[0];
  const name = titles[r] ? r : "overview";
  document.querySelectorAll(".nav-item").forEach(a =>
    a.classList.toggle("active", a.dataset.route === name));
  $("#page-title").textContent = titles[name];
  clearInterval(pollTimer); pollTimer = null;
  closeSSE();
  ({ overview: renderOverview, reviews: renderReviews, eval: renderEval, logs: renderLogs })[name]();
}
window.addEventListener("hashchange", route);

/* ---------- Overview ---------- */
async function renderOverview() {
  view.innerHTML = skeleton(4) +
    `<div class="grid cols-2 section-gap"><div class="card"><h3>Review queue</h3><div id="ov-queue"><div class="empty">loading…</div></div></div>
     <div class="card"><h3>Model circuit breakers <span class="hint">auto-recover</span></h3><div id="ov-circuits"><div class="empty">loading…</div></div></div></div>
     <div class="grid cols-2"><div class="card"><h3>Model chain</h3><div id="ov-models"><div class="empty">loading…</div></div></div>
     <div class="card"><h3>Recent activity</h3><div id="ov-activity"><div class="empty">loading…</div></div></div></div>`;
  pollTimer = setInterval(loadOverviewData, 10000);
  loadOverviewData();
}

async function loadOverviewData() {
  try {
    const [ov, q, c, m, a] = await Promise.all([
      api("/overview"), api("/queue"), api("/circuits"), api("/models"), api("/activity")]);
    setConn("ok");
    renderOverviewStats(ov, q, c);
    renderQueue(q);
    renderCircuits(c);
    renderModels(m);
    renderActivityMini(a);
  } catch (e) { setConn("err"); }
}

function renderOverviewStats(ov, q, c) {
  const active = q.items.filter(i => i.active).length;
  const pending = q.items.filter(i => i.pending_rerun).length;
  const open = c.models.filter(m => m.open).length;
  const errs = (window._activityCounts || {}).ERROR || 0;
  $("#ov-stats")?.remove();
  const stats = document.createElement("div");
  stats.id = "ov-stats"; stats.className = "grid cols-4 section-gap";
  stats.innerHTML = [
    ["Uptime", fmtDur(ov.uptime_seconds), "pid " + ov.pid],
    ["Active reviews", active, pending + " pending rerun" + (pending === 1 ? "" : "s")],
    ["Circuits open", open, c.models.length + " models tracked"],
    ["Log errors (tail)", errs, fmtBytes(ov.log_size) + " log"],
  ].map(([l, v, s]) => `<div class="card stat"><span class="label">${l}</span><span class="value">${v}</span><span class="sub">${s}</span></div>`).join("");
  view.prepend(stats);
}
const fmtBytes = (b) => b == null ? "—" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";

function renderQueue(q) {
  const el = $("#ov-queue"); if (!el) return;
  if (!q.items.length) { el.innerHTML = `<div class="empty">No reviews in flight</div>`; return; }
  el.innerHTML = `<table><tbody>${q.items.map(i => `<tr>
    <td class="mono">${esc(i.repo_full || i.key)}</td>
    <td>${i.active ? `<span class="pill ok">running</span>` : `<span class="pill muted">idle</span>`}</td>
    <td>${i.pending_rerun ? `<span class="pill warn">rerun queued</span>` : `<span class="faint">—</span>`}</td>
  </tr>`).join("")}</tbody></table>`;
}

function renderCircuits(c) {
  const el = $("#ov-circuits"); if (!el) return;
  if (!c.models.length) { el.innerHTML = `<div class="empty">No circuit state yet</div>`; return; }
  el.innerHTML = c.models.slice(0, 12).map(m => {
    const pct = m.cooldown_seconds ? Math.min(100, (m.remaining_seconds / m.cooldown_seconds) * 100) : 0;
    return `<div class="cool-row">
      <span class="cool-name" title="${esc(m.model)}">${esc(m.model.replace(/^openai\//, ""))}</span>
      <span class="cool-bar"><span class="cool-fill ${m.open ? "" : "closed"}" style="width:${m.open ? pct : 100}%"></span></span>
      <span class="cool-time">${m.open ? fmtDur(m.remaining_seconds) : "closed"}</span>
    </div>`;
  }).join("");
}

function renderModels(m) {
  const el = $("#ov-models"); if (!el) return;
  const row = (name, tag) => name
    ? `<div class="cool-row"><span class="cool-name">${esc(name)}</span><span class="pill ${tag}">${tag}</span></div>` : "";
  el.innerHTML = row(m.primary, "info") || `<div class="empty">primary model unavailable</div>`;
  (m.fallbacks || []).forEach(f => el.innerHTML += row(f, "muted"));
}

function renderActivityMini(a) {
  window._activityCounts = a.counts;
  const el = $("#ov-activity"); if (!el) return;
  const interesting = a.events.filter(e => e.level !== "DEBUG").slice(0, 12);
  el.innerHTML = interesting.length
    ? `<table><tbody>${interesting.map(e => `<tr>
        <td class="nowrap faint mono" style="font-size:11px">${esc(e.time.slice(11))}</td>
        <td><span class="badge-level badge-${e.level}">${e.level}</span></td>
        <td class="dim" style="max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.message)}</td>
      </tr>`).join("")}</tbody></table>`
    : `<div class="empty">No recent events</div>`;
}

/* ---------- Reviews ---------- */
async function renderReviews() {
  view.innerHTML = `<div class="card section-gap">
      <h3>Review activity <span class="hint">parsed from service log</span></h3>
      <div class="log-toolbar" style="border:none;padding:0 0 12px">
        <input id="rv-filter" type="search" placeholder="Filter by repo or PR…" aria-label="Filter reviews">
        <span class="log-counts" id="rv-counts"></span>
        <button class="btn btn-ghost btn-sm" id="rv-refresh">↻</button>
      </div>
      <div id="rv-table"><div class="empty">loading…</div></div>
    </div>`;
  $("#rv-refresh").onclick = loadReviews;
  $("#rv-filter").oninput = applyRvFilter;
  pollTimer = setInterval(loadReviews, 20000);
  loadReviews();
}

let _rvEvents = [];
async function loadReviews() {
  try {
    const a = await api("/activity");
    _rvEvents = a.events.filter(e => e.repo || e.pr);
    applyRvFilter();
    setConn("ok");
  } catch (e) { setConn("err"); }
}
function applyRvFilter() {
  const q = ($("#rv-filter")?.value || "").toLowerCase();
  const rows = _rvEvents.filter(e =>
    !q || (e.repo + " " + e.pr + " " + e.message).toLowerCase().includes(q));
  const el = $("#rv-table"); if (!el) return;
  $("#rv-counts").innerHTML =
    `<span class="c-err">${a_count("ERROR")}</span><span class="c-warn">${a_count("WARNING")}</span>`;
  function a_count(l) { return (_rvEvents.filter(e => e.level === l).length) || ""; }
  if (!rows.length) { el.innerHTML = `<div class="empty">No review events${q ? " matching filter" : " yet"}</div>`; return; }
  el.innerHTML = `<table><thead><tr>
      <th>Time</th><th>Level</th><th>Repo</th><th>PR</th><th>Command</th><th>Event</th><th></th>
    </tr></thead><tbody>${rows.slice(0, 80).map(e => `<tr>
      <td class="nowrap faint mono" style="font-size:11.5px">${esc(e.time.slice(5, 19).replace("T", " "))}</td>
      <td><span class="badge-level badge-${e.level}">${e.level}</span></td>
      <td class="mono">${esc(e.repo || "—")}</td>
      <td class="mono">${e.pr ? "#" + esc(e.pr) : "—"}</td>
      <td class="dim">${esc(e.command || "—")}</td>
      <td class="dim" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      <td class="nowrap">${e.repo && e.pr ? `<button class="btn btn-sm" data-repo="${esc(e.repo)}" data-pr="${esc(e.pr)}">↻ retrigger</button>` : ""}</td>
    </tr>`).join("")}</tbody></table>`;
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = () => retrigger(b.dataset.repo, b.dataset.pr, b));
}

async function retrigger(repo, pr, btn) {
  btn.disabled = true; btn.textContent = "…";
  try {
    const r = await fetch(`/retrigger?repo=${encodeURIComponent(repo)}&pr=${pr}`,
      { redirect: "manual" });
    if (r.status === 403) { toast("Retrigger token required — open /retrigger manually", "err"); }
    else { toast(`Retrigger sent for ${repo}#${pr}`); }
  } catch { toast("Retrigger request failed", "err"); }
  btn.disabled = false; btn.textContent = "↻ retrigger";
}

/* ---------- Eval ---------- */
async function renderEval() {
  view.innerHTML = `<div class="grid cols-2 section-gap">
      <div class="card"><h3>Recall rate <span class="hint">real-pipeline runs</span></h3><div id="ev-recall" class="bars"></div></div>
      <div class="card"><h3>Judge score <span class="hint">avg / 5</span></h3><div id="ev-judge" class="bars"></div></div>
    </div>
    <div class="grid cols-2 section-gap">
      <div class="card"><h3>Eval runs <span class="hint" id="ev-runs-count"></span></h3><div id="ev-runs"><div class="empty">loading…</div></div></div>
      <div class="card"><h3>Verifier case files <span class="hint">TP/FP verdicts</span></h3><div id="ev-cases"><div class="empty">loading…</div></div></div>
    </div>
    <div class="card"><h3>Spec suites</h3><div id="ev-specs"><div class="empty">loading…</div></div></div>`;
  try {
    const d = await api("/eval");
    setConn("ok");
    renderEvalData(d);
  } catch (e) { setConn("err"); $("#ev-runs").innerHTML = `<div class="empty">Failed to load eval data</div>`; }
}

function renderEvalData(d) {
  const runs = (d.runs || []).filter(r => r.kind === "run");
  const recent = runs.slice(-24);
  const bar = (vals, fmt, cls = "") => {
    const max = Math.max(...vals.map(v => v ?? 0), 0.001);
    return `<div class="bars">${vals.map((v, i) =>
      `<div class="bar-col" title="${esc(runs[i]?.run_at || "")}"><div class="bar ${cls}" style="height:${Math.max(2, ((v ?? 0) / max) * 100)}%"></div><span class="bar-x">${i % Math.ceil(vals.length / 6) === 0 ? fmt(vals[i]) : ""}</span></div>`).join("")}</div>`;
  };
  $("#ev-recall").innerHTML = recent.length ? bar(recent.map(r => r.recall_rate), v => fmtPct(v)) : `<div class="empty">No pipeline runs yet</div>`;
  $("#ev-judge").innerHTML = recent.length ? bar(recent.map(r => r.judge_score), v => (v ?? 0).toFixed(1)) : `<div class="empty">No judge scores yet</div>`;

  $("#ev-runs-count").textContent = runs.length + " total";
  $("#ev-runs").innerHTML = runs.length ? `<table><thead><tr>
      <th>Run at</th><th>Mode</th><th>Cases</th><th>Recall</th><th>P1 caught</th><th>FP</th><th>Judge</th><th>Duration</th>
    </tr></thead><tbody>${[...runs].reverse().slice(0, 40).map(r => `<tr>
      <td class="nowrap faint mono" style="font-size:11.5px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}</td>
      <td class="dim">${esc(r.mode || "—")}</td>
      <td class="mono">${fmtNum(r.total_cases)}</td>
      <td>${r.recall_rate == null ? "—" : `<span class="pill ${r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "warn" : "err"}">${fmtPct(r.recall_rate)}</span>`}</td>
      <td class="mono">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
      <td class="mono">${fmtNum(r.false_positives)}</td>
      <td class="mono">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
      <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
    </tr>`).join("")}</tbody></table>` : `<div class="empty">No eval runs recorded</div>`;

  const cases = d.case_files || [];
  $("#ev-cases").innerHTML = cases.length ? `<table><thead><tr><th>File</th><th>Cases</th><th>Kept</th><th>Dropped</th><th>Confirmed</th><th>Refuted</th></tr></thead><tbody>${[...cases].reverse().slice(0, 20).map(c => {
    const s = c.stats || {};
    return `<tr><td class="mono" style="font-size:11.5px">${esc(c.file)}</td><td class="mono">${s.cases ?? "—"}</td><td class="mono">${fmtNum(s.kept)}</td><td class="mono dim">${fmtNum(s.dropped)}</td><td class="mono" style="color:var(--accent)">${fmtNum(s.confirmed)}</td><td class="mono dim">${fmtNum(s.refuted)}</td></tr>`;
  }).join("")}</tbody></table>` : `<div class="empty">No verifier case files</div>`;

  const specs = d.specs || [];
  $("#ev-specs").innerHTML = specs.length
    ? `<div style="display:flex;flex-wrap:wrap;gap:8px">${specs.map(s => `<span class="pill info mono" style="font-size:11px">${esc(s.name)}</span>`).join("")}</div>`
    : `<div class="empty">No spec files</div>`;
}

/* ---------- Logs ---------- */
function renderLogs() {
  view.innerHTML = `<div class="log-wrap">
      <div class="log-toolbar">
        <input id="log-filter" type="search" placeholder="Filter logs… (e.g. ERROR, repo name)" aria-label="Filter logs">
        <label class="dim" style="font-size:12px;display:flex;align-items:center;gap:6px">
          <input type="checkbox" id="log-autoscroll" checked> autoscroll
        </label>
        <button class="btn btn-ghost btn-sm" id="log-pause">Pause</button>
        <div class="log-counts" id="log-counts"></div>
      </div>
      <div class="log-body" id="log-body"><div class="log-empty">connecting…</div></div>
    </div>`;
  $("#log-filter").oninput = applyLogFilter;
  $("#log-pause").onclick = togglePause;
  startSSE();
}

let logPaused = false, logLines = [];
function startSSE() {
  const body = $("#log-body"); if (!body) return;
  body.innerHTML = "";
  sse = new EventSource("/api/v1/logs/stream");
  sse.onopen = () => setConn("ok");
  sse.onerror = () => setConn("err");
  sse.onmessage = (ev) => {
    sseAlive = true;
    const line = ev.data;
    logLines.push(line);
    if (logLines.length > 2000) logLines.splice(0, logLines.length - 2000);
    appendLogLine(body, line);
    updateLogCounts();
  };
}
function closeSSE() { if (sse) { sse.close(); sse = null; } sseAlive = false; }
function togglePause() {
  logPaused = !logPaused;
  $("#log-pause").textContent = logPaused ? "Resume" : "Pause";
}
function appendLogLine(body, text) {
  if (logPaused) return;
  const div = document.createElement("div");
  div.className = "log-line";
  // highlight level words for color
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
  el.innerHTML = `<span class="c-err">${err} err</span><span class="c-warn">${warn} warn</span><span class="dim">${logLines.length} lines</span>`;
}

/* ---------- chrome ---------- */
function tickClock() {
  const el = $("#clock"); if (el) el.textContent = new Date().toLocaleTimeString();
}
$("#refresh-btn").onclick = () => route();
document.addEventListener("keydown", (e) => {
  if (e.key === "r" && !/input|textarea/i.test(document.activeElement.tagName)) route();
});

/* boot */
tickClock(); clockTimer = setInterval(tickClock, 1000);
route();
setInterval(() => { if (!sseAlive && !pollTimer) setConn("err"); }, 30000);
