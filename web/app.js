/* Shino Review ops console — vanilla JS, no dependencies. */
"use strict";

const API = "/api/dashboard";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const titles = { overview: "Now", reviews: "Reviews", eval: "Eval", logs: "Stream" };

let sse = null, sseAlive = false, pollTimer = null, clockTimer = null, tickTimer = null;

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
const fmtBytes = (b) => b == null ? "—" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";
const fmtClock = (ts) => ts ? new Date(ts * 1000).toLocaleTimeString([], { hour12: false }) : "—";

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
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .25s"; setTimeout(() => el.remove(), 260); }, 3600);
}

function setConn(state) {
  const pill = $("#conn");
  if (!pill) return;
  pill.className = "conn conn-" + state;
  $("#conn-text").textContent = state === "ok" ? "linked" : state === "err" ? "offline" : "linking";
}

function head(title, note) {
  return `<div class="page-head"><h1 class="page-title">${title}</h1><span class="page-note">${note || ""}</span></div>`;
}
function panel(title, note, body, right = "") {
  return `<section class="panel"><div class="panel-head">
    <span class="panel-title">${title}</span>
    ${note ? `<span class="panel-note">${note}</span>` : ""}
    <span style="margin-left:auto">${right}</span></div>
    <div class="panel-body">${body}</div></section>`;
}
function skel(rows = 4) {
  return `<div class="skel">${"<div class='sk-row'></div>".repeat(rows)}</div>`;
}
function empty(msg, action = "") {
  return `<div class="empty">${esc(msg)}${action}</div>`;
}
function errBox(msg) {
  return `<div class="err-box">${esc(msg)} <span class="faint">— retrying on next poll</span></div>`;
}

/* ---------- router ---------- */
function route() {
  const raw = location.hash.replace("#/", "") || "overview";
  const [r, qs] = raw.split("?");
  const name = titles[r] ? r : "overview";
  const params = new URLSearchParams(qs || "");
  document.querySelectorAll(".nav a").forEach(a =>
    a.classList.toggle("active", a.dataset.route === name));
  clearInterval(pollTimer); clearInterval(tickTimer); pollTimer = tickTimer = null;
  closeSSE();
  ({ overview: renderOverview, reviews: () => renderReviews(params), eval: renderEval, logs: renderLogs })[name]();
}
window.addEventListener("hashchange", route);

/* ---------- Now ---------- */
async function renderOverview() {
  view.innerHTML = head("Now", "service state") +
    `<div class="panel"><div class="stats" id="ov-stats">${skel(4)}</div></div>` +
    panel("Dispatch queue", "coalesced per-PR reviews", `<div id="ov-queue">${skel(3)}</div>`) +
    panel("Model breakers", "open circuits retry automatically", `<div id="ov-breakers">${skel(4)}</div>`) +
    panel("Fallback chain", "primary first, then in order", `<div id="ov-chain">${skel(1)}</div>`) +
    panel("Recent events", "from the service log", `<div id="ov-events">${skel(3)}</div>`);
  pollTimer = setInterval(loadOverviewData, 10000);
  tickTimer = setInterval(tickElapsed, 1000);
  loadOverviewData();
}

function tickElapsed() {
  document.querySelectorAll("[data-since]").forEach(el => {
    el.textContent = fmtDur(Date.now() / 1000 - Number(el.dataset.since));
  });
}

async function loadOverviewData() {
  try {
    const [ov, q, c, m, a] = await Promise.all([
      api("/overview"), api("/queue"), api("/circuits"), api("/models"), api("/activity")]);
    setConn("ok");
    renderStats(ov, q, c, a);
    renderQueue(q);
    renderBreakers(c);
    renderChain(m);
    renderEvents(a);
  } catch (e) {
    setConn("err");
    ["ov-queue", "ov-breakers", "ov-chain", "ov-events"].forEach(id => {
      const el = document.getElementById(id);
      if (el && !el.dataset.loaded) el.innerHTML = errBox("Dashboard API unreachable");
    });
  }
}

function renderStats(ov, q, c, a) {
  const el = $("#ov-stats"); if (!el) return;
  const active = q.items.filter(i => i.active).length;
  const pending = q.items.filter(i => i.pending_rerun).length;
  const open = c.models.filter(m => m.open).length;
  const errs = (a.counts || {}).ERROR || 0;
  el.className = "stats";
  el.innerHTML = [
    ["Uptime", fmtDur(ov.uptime_seconds), `pid ${ov.pid}`],
    ["In review", active, `${pending} rerun${pending === 1 ? "" : "s"} waiting`],
    ["Breakers open", open, `${c.models.length} models`],
    ["Errors · log tail", errs, fmtBytes(ov.log_size)],
  ].map(([l, v, s]) => `<div class="stat"><span class="s-label">${l}</span>
      <span class="s-num ${l.startsWith("Errors") && errs ? "bad" : ""}">${v}</span>
      <span class="s-sub">${s}</span></div>`).join("");
}

function renderQueue(q) {
  const el = $("#ov-queue"); if (!el) return;
  el.dataset.loaded = "1";
  if (!q.items.length) { el.innerHTML = empty("No reviews in flight."); return; }
  const now = Date.now() / 1000;
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>Repository</th><th>PR</th><th>State</th><th>Elapsed</th><th>Rerun</th>
    </tr></thead><tbody>${q.items.map(i => {
      const pr = (i.api_url.match(/\/pulls\/(\d+)/) || [])[1] || "";
      return `<tr>
        <td class="mono nowrap">${esc(i.repo_full || i.key)}</td>
        <td class="mono">${pr ? "#" + esc(pr) : "—"}</td>
        <td><span class="st ${i.active ? "st-run" : "st-idle"}">${i.active ? "running" : "idle"}</span></td>
        <td class="mono nowrap" ${i.active ? `data-since="${now}"` : ""}>${i.active ? "0s" : "—"}</td>
        <td>${i.pending_run
          ? `<span class="st st-wait">queued</span>` : `<span class="faint">—</span>`}</td>
      </tr>`;
    }).join("")}</tbody></table>`;
}

function renderBreakers(c) {
  const el = $("#ov-breakers"); if (!el) return;
  el.dataset.loaded = "1";
  if (!c.models.length) { el.innerHTML = empty("No breaker state recorded yet."); return; }
  el.innerHTML = c.models.slice(0, 14).map(m => {
    const pct = m.cooldown_seconds ? Math.min(100, (m.remaining_seconds / m.cooldown_seconds) * 100) : 0;
    return `<div class="breaker ${m.open ? "open" : "closed"}">
      <span class="b-name" title="${esc(m.model)}">${esc(m.model.replace(/^openai\//, ""))}</span>
      <span class="b-track"><span class="b-fill" style="width:${m.open ? pct : 100}%"></span></span>
      <span class="b-state">${m.open ? `open ${fmtDur(m.remaining_seconds)}` : "closed"}</span>
      <span class="b-kind">${esc(m.kind)}</span>
    </div>`;
  }).join("");
}

function renderChain(m) {
  const el = $("#ov-chain"); if (!el) return;
  el.dataset.loaded = "1";
  const links = [];
  if (m.primary) links.push(`<span class="link primary">${esc(m.primary)}</span>`);
  (m.fallbacks || []).forEach(f => links.push(`<span class="link">${esc(f)}</span>`));
  el.innerHTML = links.length ? `<div class="chain">${links.join("")}</div>`
    : empty("Model chain unavailable.");
}

function renderEvents(a) {
  const el = $("#ov-events"); if (!el) return;
  el.dataset.loaded = "1";
  const rows = (a.events || []).filter(e => e.level !== "DEBUG").slice(0, 10);
  el.innerHTML = !rows.length ? empty("Quiet — no events in the log tail.")
    : `<table class="tbl"><thead><tr><th>Time</th><th>Level</th><th>Event</th></tr></thead><tbody>${
      rows.map(e => `<tr>
        <td class="nowrap faint mono" style="font-size:11px">${esc(fmtClock(e.ts) || e.time.slice(11))}</td>
        <td><span class="lvl lvl-${e.level}">${e.level}</span></td>
        <td class="dim" style="max-width:520px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      </tr>`).join("")}</tbody></table>`;
}

/* ---------- Reviews ---------- */
async function renderReviews(params) {
  const q = params.get("q") || "";
  view.innerHTML = head("Reviews", "events parsed from the service log") +
    `<div class="toolbar">
      <input id="rv-filter" type="search" placeholder="Filter by repo, PR, or text…" value="${esc(q)}" aria-label="Filter reviews">
      <span class="t-meta" id="rv-counts"></span>
      <button class="btn btn-ghost btn-sm" id="rv-refresh">Reload</button>
    </div>
    <div class="panel"><div id="rv-table">${skel(5)}</div></div>`;
  $("#rv-refresh").onclick = loadReviews;
  $("#rv-filter").oninput = () => {
    const v = $("#rv-filter").value;
    history.replaceState(null, "", `#/reviews${v ? "?q=" + encodeURIComponent(v) : ""}`);
    applyRvFilter();
  };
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
  } catch (e) {
    setConn("err");
    const el = $("#rv-table");
    if (el && !el.dataset.loaded) el.innerHTML = errBox("Dashboard API unreachable");
  }
}
function applyRvFilter() {
  const q = ($("#rv-filter")?.value || "").toLowerCase();
  const rows = _rvEvents.filter(e =>
    !q || (e.repo + " " + e.pr + " " + e.message).toLowerCase().includes(q));
  const el = $("#rv-table"); if (!el) return;
  el.dataset.loaded = "1";
  const errs = _rvEvents.filter(e => e.level === "ERROR").length;
  const warns = _rvEvents.filter(e => e.level === "WARNING").length;
  const meta = $("#rv-counts");
  if (meta) meta.textContent = `${rows.length} shown · ${errs} errors · ${warns} warnings`;
  if (!rows.length) { el.innerHTML = empty(q ? "No events match that filter." : "No review events recorded yet."); return; }
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>When</th><th>Level</th><th>Repository</th><th>PR</th><th>Command</th><th>Event</th><th></th>
    </tr></thead><tbody>${rows.slice(0, 80).map(e => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc(e.time.slice(5, 19).replace("T", " "))}</td>
      <td><span class="lvl lvl-${e.level}">${e.level}</span></td>
      <td class="mono nowrap">${esc(e.repo || "—")}</td>
      <td class="mono">${e.pr ? "#" + esc(e.pr) : "—"}</td>
      <td class="dim">${esc(e.command || "—")}</td>
      <td class="dim" style="max-width:380px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      <td class="nowrap">${e.repo && e.pr ? `<button class="btn btn-ghost btn-sm" data-repo="${esc(e.repo)}" data-pr="${esc(e.pr)}">retrigger</button>` : ""}</td>
    </tr>`).join("")}</tbody></table>`;
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = () => retrigger(b.dataset.repo, b.dataset.pr, b));
}

async function retrigger(repo, pr, btn) {
  btn.disabled = true; btn.textContent = "…";
  try {
    const r = await fetch(`/retrigger?repo=${encodeURIComponent(repo)}&pr=${pr}`, { redirect: "manual" });
    if (r.status === 403) toast("Retrigger needs a token — use the /retrigger link", "err");
    else toast(`Retrigger sent — ${repo} #${pr}`);
  } catch { toast("Retrigger request failed", "err"); }
  btn.disabled = false; btn.textContent = "retrigger";
}

/* ---------- Eval ---------- */
async function renderEval() {
  view.innerHTML = head("Eval", "benchmarks & verifier history") +
    panel("Recall & judge score", "real-pipeline runs, last 24", `<div class="toolbar" style="margin-bottom:8px">
        <div style="flex:1;min-width:280px"><div class="faint" style="font-size:12px;margin-bottom:4px">Recall rate</div><div id="ev-recall" class="bars"></div></div>
        <div style="flex:1;min-width:280px"><div class="faint" style="font-size:12px;margin-bottom:4px">Judge score / 5</div><div id="ev-judge" class="bars"></div></div>
      </div>`) +
    `<div id="ev-runs">${skel(5)}</div>` +
    `<div id="ev-cases">${skel(4)}</div>` +
    `<div id="ev-specs">${skel(2)}</div>`;
  try {
    const d = await api("/eval");
    setConn("ok");
    renderEvalData(d);
  } catch (e) {
    setConn("err");
    $("#ev-runs").innerHTML = errBox("Could not load eval data");
  }
}

function renderEvalData(d) {
  const runs = (d.runs || []).filter(r => r.kind === "run");
  const recent = runs.slice(-24);
  const bars = (vals, fmt) => {
    const max = Math.max(...vals.map(v => v ?? 0), 0.001);
    const step = Math.ceil(vals.length / 8);
    return `<div class="bars">${vals.map((v, i) =>
      `<div class="bar-col"><div class="bar ${i === vals.length - 1 ? "latest" : ""}" style="height:${Math.max(2, ((v ?? 0) / max) * 100)}%"></div><span class="bar-x">${i % step === 0 ? fmt(v) : ""}</span></div>`).join("")}</div>`;
  };
  const rEl = $("#ev-recall"), jEl = $("#ev-judge");
  if (rEl) rEl.innerHTML = recent.length ? bars(recent.map(r => r.recall_rate), v => fmtPct(v)) : empty("No pipeline runs yet.");
  if (jEl) jEl.innerHTML = recent.length ? bars(recent.map(r => r.judge_score), v => (v ?? 0).toFixed(1)) : empty("No judge scores yet.");

  $("#ev-runs").innerHTML = panel("Run ledger", `${runs.length} recorded`,
    runs.length ? `<table class="tbl"><thead><tr>
      <th>Run at</th><th>Mode</th><th>Cases</th><th>Recall</th><th>P1</th><th>FP</th><th>Judge</th><th>Duration</th>
    </tr></thead><tbody>${[...runs].reverse().slice(0, 40).map(r => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}</td>
      <td class="dim">${esc(r.mode || "—")}</td>
      <td class="num">${fmtNum(r.total_cases)}</td>
      <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
      <td class="num">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
      <td class="num">${fmtNum(r.false_positives)}</td>
      <td class="num">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
      <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
    </tr>`).join("")}</tbody></table>` : empty("No eval runs recorded."));

  const cases = d.case_files || [];
  $("#ev-cases").innerHTML = panel("Verifier verdicts", "kept / dropped / confirmed per file",
    cases.length ? `<table class="tbl"><thead><tr><th>File</th><th>Cases</th><th>Kept</th><th>Dropped</th><th>Confirmed</th><th>Refuted</th></tr></thead><tbody>${[...cases].reverse().slice(0, 20).map(c => {
      const s = c.stats || {};
      return `<tr><td class="mono" style="font-size:11.5px">${esc(c.file)}</td><td class="num">${s.cases ?? "—"}</td><td class="num">${fmtNum(s.kept)}</td><td class="num dim">${fmtNum(s.dropped)}</td><td class="num" style="color:var(--ok)">${fmtNum(s.confirmed)}</td><td class="num dim">${fmtNum(s.refuted)}</td></tr>`;
    }).join("")}</tbody></table>` : empty("No verifier case files."));

  const specs = d.specs || [];
  $("#ev-specs").innerHTML = panel("Spec suites", `${specs.length} registered`,
    specs.length ? `<div class="chain">${specs.map(s => `<span class="link">${esc(s.name)}</span>`).join("")}</div>`
      : empty("No spec files."));
}

/* ---------- Stream ---------- */
function renderLogs() {
  view.innerHTML = head("Stream", "live service log") +
    `<div class="stream">
      <div class="stream-bar">
        <input id="log-filter" type="search" placeholder="Filter — e.g. ERROR, Kondate, timeout" aria-label="Filter logs">
        <label><input type="checkbox" id="log-autoscroll" checked> follow</label>
        <button class="btn btn-ghost btn-sm" id="log-pause">pause</button>
        <div class="stream-counts" id="log-counts"></div>
      </div>
      <div class="stream-body" id="log-body"><div class="faint" style="color:var(--text-3)">connecting…</div></div>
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
  if (b) b.textContent = logPaused ? "resume" : "pause";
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
  el.innerHTML = `<span class="c-err">${err} err</span><span class="c-warn">${warn} warn</span><span>${logLines.length} lines</span>`;
}

/* ---------- chrome ---------- */
function tickClock() { const el = $("#clock"); if (el) el.textContent = new Date().toLocaleTimeString([], { hour12: false }); }
$("#refresh").onclick = () => route();
document.addEventListener("keydown", (e) => {
  if ((e.key === "r" || e.key === "R") && !/input|textarea/i.test(document.activeElement.tagName)) route();
});
tickClock(); clockTimer = setInterval(tickClock, 1000);
route();
setInterval(() => { if (!sseAlive && !pollTimer) setConn("err"); }, 30000);
