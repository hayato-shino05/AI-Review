/* Shino Review ops ledger — vanilla JS, no dependencies. */
"use strict";

const API = "/api/dashboard";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const titles = { overview: "Now", reviews: "Reviews", eval: "Eval", logs: "Stream" };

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
const fmtBytes = (b) => b == null ? "—" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";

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
  setTimeout(() => el.remove(), 3600);
}

function setConn(state) {
  const pill = $("#conn-pill");
  pill.className = "conn conn-" + state;
  $("#conn-text").textContent = state === "ok" ? "linked" : state === "err" ? "offline" : "linking…";
}

function sheetHead(title, meta = "") {
  return `<div class="sheet-head"><h2 class="sheet-title">${title}</h2><span class="sheet-meta">${meta}</span></div>`;
}
function entry(no, title, note, body) {
  return `<section class="entry"><div class="entry-head">
    <span class="entry-no">${no}</span><h3 class="entry-title">${title}</h3>
    <span class="entry-note">${note}</span></div>${body}</section>`;
}
function skel() { return `<div class="skel"></div>`; }

/* ---------- router ---------- */
function route() {
  const r = (location.hash.replace("#/", "") || "overview").split("?")[0];
  const name = titles[r] ? r : "overview";
  document.querySelectorAll(".tabs a").forEach(a =>
    a.classList.toggle("active", a.dataset.route === name));
  clearInterval(pollTimer); pollTimer = null;
  closeSSE();
  ({ overview: renderOverview, reviews: renderReviews, eval: renderEval, logs: renderLogs })[name]();
}
window.addEventListener("hashchange", route);

/* ---------- Now (overview) ---------- */
async function renderOverview() {
  view.innerHTML = sheetHead("Now", "service state") + skel();
  pollTimer = setInterval(loadOverviewData, 10000);
  loadOverviewData();
}

async function loadOverviewData() {
  try {
    const [ov, q, c, m, a] = await Promise.all([
      api("/overview"), api("/queue"), api("/circuits"), api("/models"), api("/activity")]);
    setConn("ok");
    renderVitals(ov, q, c, a);
    renderQueueEntry(q);
    renderCircuitsEntry(c);
    renderModelsEntry(m);
    renderActivityEntry(a);
  } catch (e) { setConn("err"); }
}

function renderVitals(ov, q, c, a) {
  const active = q.items.filter(i => i.active).length;
  const pending = q.items.filter(i => i.pending_rerun).length;
  const open = c.models.filter(m => m.open).length;
  const errs = (a.counts || {}).ERROR || 0;
  const health = open === 0 && active === 0 ? "steady" : open > 0 ? "strained" : "busy";
  const vitals = document.createElement("div");
  vitals.className = "vitals";
  vitals.innerHTML = [
    ["Uptime", fmtDur(ov.uptime_seconds), `pid ${ov.pid} · py ${ov.python}`, ""],
    ["In review", active, `${pending} rerun${pending === 1 ? "" : "s"} waiting`, active ? "" : ""],
    ["Circuits open", open, `${c.models.length} models watched`, open ? "alert" : ""],
    ["Errors · tail", errs, `${fmtBytes(ov.log_size)} log`, errs ? "alert" : ""],
  ].map(([l, v, s, cls]) => `<div class="vital ${cls}">
      <span class="v-label">${l}</span><span class="v-num">${v}</span>
      <div class="v-sub">${s}</div></div>`).join("");
  const old = $(".vitals"); if (old) old.replaceWith(vitals);
  else view.insertAdjacentHTML("afterbegin", vitals.outerHTML);
  // status line under title
  const meta = $(".sheet-meta");
  if (meta) meta.textContent = `${health} — updated ${new Date().toLocaleTimeString()}`;
}

function renderQueueEntry(q) {
  const body = !q.items.length
    ? `<div class="empty">Nothing in flight.</div>`
    : `<table class="ledger-table"><thead><tr><th>Repository</th><th>State</th><th>Rerun</th></tr></thead><tbody>${
      q.items.map(i => `<tr>
        <td class="mono">${esc(i.repo_full || i.key)}</td>
        <td><span class="mark ${i.active ? "mark-run" : "mark-idle"}">${i.active ? "running" : "idle"}</span></td>
        <td>${i.pending_rerun ? `<span class="mark mark-wait">queued</span>` : `<span class="faint">—</span>`}</td>
      </tr>`).join("")}</tbody></table>`;
  upsertEntry("queue", "01", "Review queue", "coalesced dispatches", body);
}

function renderCircuitsEntry(c) {
  const body = !c.models.length
    ? `<div class="empty">No breaker state recorded yet.</div>`
    : c.models.slice(0, 14).map(m => {
      const pct = m.cooldown_seconds ? Math.min(100, (m.remaining_seconds / m.cooldown_seconds) * 100) : 0;
      return `<div class="circuit ${m.open ? "open" : "closed"}">
        <span class="c-name" title="${esc(m.model)}">${esc(m.model.replace(/^openai\//, ""))}</span>
        <span class="c-track"><span class="c-fill" style="width:${m.open ? pct : 100}%"></span></span>
        <span class="c-state">${m.open ? `open · ${fmtDur(m.remaining_seconds)}` : "closed"}</span>
        <span class="faint mono" style="font-size:10.5px">${esc(m.kind)}</span>
      </div>`;
    }).join("");
  upsertEntry("circuits", "02", "Model breakers", "open circuits retry automatically", body);
}

function renderModelsEntry(m) {
  const links = [];
  if (m.primary) links.push(`<span class="link primary">${esc(m.primary)}</span>`);
  (m.fallbacks || []).forEach(f => links.push(`<span class="link">${esc(f)}</span>`));
  const body = links.length ? `<div class="chain">${links.join("")}</div>`
    : `<div class="empty">Model chain unavailable.</div>`;
  upsertEntry("models", "03", "Fallback chain", "primary first, then in order", body);
}

function renderActivityEntry(a) {
  const rows = (a.events || []).filter(e => e.level !== "DEBUG").slice(0, 10);
  const body = !rows.length ? `<div class="empty">Quiet — no events in the log tail.</div>`
    : `<table class="ledger-table"><thead><tr><th>Time</th><th>Level</th><th>Event</th></tr></thead><tbody>${
      rows.map(e => `<tr>
        <td class="nowrap faint mono" style="font-size:11px">${esc(e.time.slice(11))}</td>
        <td><span class="lvl lvl-${e.level}">${e.level}</span></td>
        <td class="dim" style="max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      </tr>`).join("")}</tbody></table>`;
  upsertEntry("activity", "04", "Recent events", "from the service log", body);
}

const ENTRY_ORDER = ["queue", "circuits", "models", "activity"];
function upsertEntry(id, no, title, note, bodyHtml) {
  let el = document.getElementById("entry-" + id);
  const html = entry(no, title, note, bodyHtml);
  if (!el) {
    el = document.createElement("div");
    el.id = "entry-" + id;
    el.innerHTML = html;
    // insert keeping declared order
    const idx = ENTRY_ORDER.indexOf(id);
    const siblings = [...view.querySelectorAll("[id^='entry-']")];
    const next = siblings.find(s => ENTRY_ORDER.indexOf(s.id.slice(6)) > idx);
    if (next) view.insertBefore(el, next); else view.appendChild(el);
  } else {
    el.innerHTML = html;
  }
}

/* ---------- Reviews ---------- */
async function renderReviews() {
  view.innerHTML = sheetHead("Reviews", "events parsed from the service log") +
    `<div class="toolbar">
      <input id="rv-filter" type="search" placeholder="Filter by repo, PR, or text…" aria-label="Filter reviews">
      <span class="sheet-meta" id="rv-counts"></span>
      <button class="btn btn-quiet btn-sm" id="rv-refresh">Reload</button>
    </div>
    <div id="rv-table">${skel()}</div>`;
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
  const errs = _rvEvents.filter(e => e.level === "ERROR").length;
  const warns = _rvEvents.filter(e => e.level === "WARNING").length;
  $("#rv-counts").textContent = `${rows.length} shown · ${errs} errors · ${warns} warnings`;
  if (!rows.length) { el.innerHTML = `<div class="empty">No review events${q ? " match that filter" : " recorded yet"}.</div>`; return; }
  el.innerHTML = `<table class="ledger-table"><thead><tr>
      <th>When</th><th>Level</th><th>Repository</th><th>PR</th><th>Command</th><th>Event</th><th></th>
    </tr></thead><tbody>${rows.slice(0, 80).map(e => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc(e.time.slice(5, 19).replace("T", " "))}</td>
      <td><span class="lvl lvl-${e.level}">${e.level}</span></td>
      <td class="mono">${esc(e.repo || "—")}</td>
      <td class="mono">${e.pr ? "#" + esc(e.pr) : "—"}</td>
      <td class="dim">${esc(e.command || "—")}</td>
      <td class="dim" style="max-width:360px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      <td class="nowrap">${e.repo && e.pr ? `<button class="btn btn-quiet btn-sm" data-repo="${esc(e.repo)}" data-pr="${esc(e.pr)}">retrigger</button>` : ""}</td>
    </tr>`).join("")}</tbody></table>`;
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = () => retrigger(b.dataset.repo, b.dataset.pr, b));
}

async function retrigger(repo, pr, btn) {
  btn.disabled = true; btn.textContent = "…";
  try {
    const r = await fetch(`/retrigger?repo=${encodeURIComponent(repo)}&pr=${pr}`, { redirect: "manual" });
    if (r.status === 403) toast("Retrigger needs a token — use the /retrigger link instead", "err");
    else toast(`Retrigger sent — ${repo} #${pr}`);
  } catch { toast("Retrigger request failed", "err"); }
  btn.disabled = false; btn.textContent = "retrigger";
}

/* ---------- Eval ---------- */
async function renderEval() {
  view.innerHTML = sheetHead("Eval", "benchmarks & verifier history") +
    `<div class="entry"><div class="entry-head"><span class="entry-no">A</span>
      <h3 class="entry-title">Recall &amp; judge score</h3><span class="entry-note">real-pipeline runs, last 24</span></div>
      <div class="toolbar" style="padding-bottom:8px">
        <div style="flex:1;min-width:280px"><div class="faint mono" style="font-size:10.5px;letter-spacing:.1em;text-transform:uppercase;margin-bottom:4px">Recall rate</div><div id="ev-recall" class="bars"></div></div>
        <div style="flex:1;min-width:280px"><div class="faint mono" style="font-size:10.5px;letter-spacing:.1em;text-transform:uppercase;margin-bottom:4px">Judge score / 5</div><div id="ev-judge" class="bars"></div></div>
      </div></div>
    <div id="ev-runs">${skel()}</div>
    <div id="ev-cases">${skel()}</div>
    <div id="ev-specs">${skel()}</div>`;
  try {
    const d = await api("/eval");
    setConn("ok");
    renderEvalData(d);
  } catch (e) { setConn("err"); $("#ev-runs").innerHTML = `<div class="empty">Could not load eval data.</div>`; }
}

function renderEvalData(d) {
  const runs = (d.runs || []).filter(r => r.kind === "run");
  const recent = runs.slice(-24);
  const bars = (vals, fmt) => {
    const max = Math.max(...vals.map(v => v ?? 0), 0.001);
    const step = Math.ceil(vals.length / 8);
    return `<div class="bars">${vals.map((v, i) =>
      `<div class="bar-col"><div class="bar ${i === vals.length - 1 ? "hot" : ""}" style="height:${Math.max(2, ((v ?? 0) / max) * 100)}%"></div><span class="bar-x">${i % step === 0 ? fmt(v) : ""}</span></div>`).join("")}</div>`;
  };
  $("#ev-recall").innerHTML = recent.length ? bars(recent.map(r => r.recall_rate), v => fmtPct(v)) : `<div class="empty">No pipeline runs yet.</div>`;
  $("#ev-judge").innerHTML = recent.length ? bars(recent.map(r => r.judge_score), v => (v ?? 0).toFixed(1)) : `<div class="empty">No judge scores yet.</div>`;

  $("#ev-runs").innerHTML = entry("B", "Run ledger", `${runs.length} recorded`,
    runs.length ? `<table class="ledger-table"><thead><tr>
      <th>Run at</th><th>Mode</th><th>Cases</th><th>Recall</th><th>P1</th><th>FP</th><th>Judge</th><th>Duration</th>
    </tr></thead><tbody>${[...runs].reverse().slice(0, 40).map(r => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}</td>
      <td class="dim">${esc(r.mode || "—")}</td>
      <td class="mono">${fmtNum(r.total_cases)}</td>
      <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
      <td class="mono">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
      <td class="mono">${fmtNum(r.false_positives)}</td>
      <td class="mono">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
      <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
    </tr>`).join("")}</tbody></table>` : `<div class="empty">No eval runs recorded.</div>`);

  const cases = d.case_files || [];
  $("#ev-cases").innerHTML = entry("C", "Verifier verdicts", "TP / FP per case file",
    cases.length ? `<table class="ledger-table"><thead><tr><th>File</th><th>Cases</th><th>Kept</th><th>Dropped</th><th>Confirmed</th><th>Refuted</th></tr></thead><tbody>${[...cases].reverse().slice(0, 20).map(c => {
      const s = c.stats || {};
      return `<tr><td class="mono" style="font-size:11px">${esc(c.file)}</td><td class="mono">${s.cases ?? "—"}</td><td class="mono">${fmtNum(s.kept)}</td><td class="mono dim">${fmtNum(s.dropped)}</td><td class="mono" style="color:var(--ok)">${fmtNum(s.confirmed)}</td><td class="mono dim">${fmtNum(s.refuted)}</td></tr>`;
    }).join("")}</tbody></table>` : `<div class="empty">No verifier case files.</div>`);

  const specs = d.specs || [];
  $("#ev-specs").innerHTML = entry("D", "Spec suites", `${specs.length} registered`,
    specs.length ? `<div class="chain">${specs.map(s => `<span class="link">${esc(s.name)}</span>`).join("")}</div>`
      : `<div class="empty">No spec files.</div>`);
}

/* ---------- Stream (logs) ---------- */
function renderLogs() {
  view.innerHTML = sheetHead("Stream", "live service log") +
    `<div class="stream">
      <div class="stream-bar">
        <input id="log-filter" type="search" placeholder="Filter — e.g. ERROR, Kondate, timeout" aria-label="Filter logs">
        <label><input type="checkbox" id="log-autoscroll" checked> follow</label>
        <button class="btn btn-quiet btn-sm" id="log-pause" style="color:#e8e2d4;border-color:#3a342a">pause</button>
        <div class="stream-counts" id="log-counts"></div>
      </div>
      <div class="stream-body" id="log-body"><div class="faint" style="color:#6b6353">connecting…</div></div>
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
  el.innerHTML = `<span class="c-err">${err} err</span><span class="c-warn">${warn} warn</span><span class="dim">${logLines.length} lines</span>`;
}

/* ---------- chrome ---------- */
function tickClock() { const el = $("#clock"); if (el) el.textContent = new Date().toLocaleTimeString(); }
$("#conn-pill") && ($("#conn-pill").title = "service link state");
document.addEventListener("keydown", (e) => {
  if (e.key === "r" && !/input|textarea/i.test(document.activeElement.tagName)) route();
});
tickClock(); clockTimer = setInterval(tickClock, 1000);
route();
setInterval(() => { if (!sseAlive && !pollTimer) setConn("err"); }, 30000);
