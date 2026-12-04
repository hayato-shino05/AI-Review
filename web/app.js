/* Shino Review ops console — vanilla JS, no dependencies. */
"use strict";

const API = "/api/dashboard";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const titles = { overview: 1, reviews: 1, eval: 1, benchmark: 1, logs: 1, settings: 1 };

/* ---------- i18n ---------- */
const I18N = {
  en: {
    "nav.overview": "Now", "nav.reviews": "Reviews", "nav.eval": "Eval",
    "nav.benchmark": "Benchmark", "nav.logs": "Stream", "nav.settings": "Settings",
    "conn.ok": "linked", "conn.err": "offline", "conn.wait": "linking",
    "conn.title": "service link", "refresh.title": "Reload view (R)",

    "page.overview": "Now", "page.overview.note": "service state",
    "page.reviews": "Reviews", "page.reviews.note": "events parsed from the service log",
    "page.eval": "Eval", "page.eval.note": "benchmarks & verifier history",
    "page.benchmark": "Benchmark", "page.benchmark.note": "eval runs, compared",
    "page.logs": "Stream", "page.logs.note": "live service log",
    "page.settings": "Settings", "page.settings.note": "effective runtime config — read only",

    "ov.queue": "Dispatch queue", "ov.queue.note": "coalesced per-PR reviews",
    "ov.breakers": "Model breakers", "ov.breakers.note": "open circuits retry automatically",
    "ov.chain": "Fallback chain", "ov.chain.note": "primary first, then in order",
    "ov.events": "Recent events", "ov.events.note": "from the service log",
    "stat.uptime": "Uptime", "stat.in_review": "In review",
    "stat.breakers_open": "Breakers open", "stat.errors": "Errors · log tail",
    "stat.pid": "pid {pid}", "stat.reruns": "{n} rerun(s) waiting", "stat.models": "{n} models",
    "th.repo": "Repository", "th.pr": "PR", "th.state": "State", "th.elapsed": "Elapsed", "th.rerun": "Rerun",
    "st.running": "running", "st.idle": "idle", "st.queued": "queued",
    "empty.queue": "No reviews in flight.",
    "empty.breakers": "No breaker state recorded yet.",
    "empty.chain": "Model chain unavailable.",
    "th.when": "When", "th.level": "Level", "th.event": "Event",
    "empty.events": "Quiet — no events in the log tail.",
    "err.api": "Dashboard API unreachable", "err.retry": "— retrying on next poll",

    "rv.filter_ph": "Filter by repo, PR, or text…",
    "btn.reload": "Reload",
    "rv.counts": "{shown} shown · {errs} errors · {warns} warnings",
    "empty.rv_filter": "No events match that filter.",
    "empty.rv_none": "No review events recorded yet.",
    "th.command": "Command",
    "btn.retrigger": "retrigger",
    "toast.needs_token": "Retrigger needs a token — use the /retrigger link",
    "toast.retriggered": "Retrigger sent — {repo} #{pr}",
    "toast.retrigger_fail": "Retrigger request failed",

    "ev.recall_judge": "Recall & judge score", "ev.recall_judge.note": "real-pipeline runs, last 24",
    "ev.recall_lbl": "Recall rate", "ev.judge_lbl": "Judge score / 5",
    "empty.no_runs": "No pipeline runs yet.", "empty.no_judge": "No judge scores yet.",
    "ev.ledger": "Run ledger", "ev.ledger.note": "{n} recorded",
    "th.run_at": "Run at", "th.mode": "Mode", "th.cases": "Cases", "th.recall": "Recall",
    "th.p1": "P1", "th.fp": "FP", "th.judge": "Judge", "th.duration": "Duration",
    "empty.eval_runs": "No eval runs recorded.",
    "ev.verdicts": "Verifier verdicts", "ev.verdicts.note": "kept / dropped / confirmed per file",
    "th.file": "File", "th.kept": "Kept", "th.dropped": "Dropped",
    "th.confirmed": "Confirmed", "th.refuted": "Refuted",
    "empty.case_files": "No verifier case files.",
    "ev.specs": "Spec suites", "ev.specs.note": "{n} registered", "empty.specs": "No spec files.",
    "err.eval": "Could not load eval data",

    "bm.latest": "Latest run",
    "bm.recall": "Recall", "bm.judge": "Judge", "bm.p1": "P1 caught",
    "bm.fp": "False positives", "bm.duration": "Duration",
    "bm.delta": "vs previous",
    "bm.comparison": "Run comparison", "bm.comparison.note": "delta vs previous run",
    "bm.best": "best recall",
    "empty.benchmark": "No eval runs recorded yet.",
    "bm.research": "Research notes", "bm.research.note": "titles from research/benchmark*.md",
    "th.title": "Title", "th.size": "Size",
    "empty.bench_files": "No research benchmark notes found.",
    "err.benchmark": "Could not load benchmark data",

    "lg.filter_ph": "Filter — e.g. ERROR, Kondate, timeout",
    "lg.follow": "follow", "lg.pause": "pause", "lg.resume": "resume",
    "lg.connecting": "connecting…",
    "lg.errs": "{n} err", "lg.warns": "{n} warn", "lg.lines": "{n} lines",

    "set.groups.model": "Model & provider", "set.groups.github": "GitHub app",
    "set.groups.openai": "OpenAI endpoint", "set.groups.review": "Review pipeline",
    "set.groups.skills": "Skills",
    "set.note_restart": "read-only view — config changes require a service restart",
    "set.loading": "Loading settings…", "empty.settings": "No settings reported.",
    "err.settings": "Could not load settings",
  },
  vi: {
    "nav.overview": "Hiện tại", "nav.reviews": "Đánh giá", "nav.eval": "Eval",
    "nav.benchmark": "Benchmark", "nav.logs": "Luồng log", "nav.settings": "Cài đặt",
    "conn.ok": "đã kết nối", "conn.err": "mất kết nối", "conn.wait": "đang kết nối",
    "conn.title": "liên kết dịch vụ", "refresh.title": "Tải lại (R)",

    "page.overview": "Hiện tại", "page.overview.note": "trạng thái dịch vụ",
    "page.reviews": "Đánh giá", "page.reviews.note": "sự kiện đọc từ log dịch vụ",
    "page.eval": "Eval", "page.eval.note": "benchmark & lịch sử verifier",
    "page.benchmark": "Benchmark", "page.benchmark.note": "các lần chạy eval, so sánh",
    "page.logs": "Luồng log", "page.logs.note": "log dịch vụ trực tiếp",
    "page.settings": "Cài đặt", "page.settings.note": "cấu hình hiệu lực — chỉ đọc",

    "ov.queue": "Hàng đợi dispatch", "ov.queue.note": "review được gộp theo PR",
    "ov.breakers": "Bộ ngắt mạch model", "ov.breakers.note": "mạch hở tự thử lại",
    "ov.chain": "Chuỗi fallback", "ov.chain.note": "model chính trước, rồi theo thứ tự",
    "ov.events": "Sự kiện gần đây", "ov.events.note": "từ log dịch vụ",
    "stat.uptime": "Thời gian chạy", "stat.in_review": "Đang review",
    "stat.breakers_open": "Mạch đang hở", "stat.errors": "Lỗi · cuối log",
    "stat.pid": "pid {pid}", "stat.reruns": "{n} lượt chạy lại đang chờ", "stat.models": "{n} model",
    "th.repo": "Repository", "th.pr": "PR", "th.state": "Trạng thái", "th.elapsed": "Đã chạy", "th.rerun": "Chạy lại",
    "st.running": "đang chạy", "st.idle": "rảnh", "st.queued": "đã xếp hàng",
    "empty.queue": "Không có review nào đang chạy.",
    "empty.breakers": "Chưa có trạng thái circuit nào được ghi.",
    "empty.chain": "Không có chuỗi model.",
    "th.when": "Thời điểm", "th.level": "Mức", "th.event": "Sự kiện",
    "empty.events": "Yên tĩnh — không có sự kiện trong log.",
    "err.api": "Không kết nối được Dashboard API", "err.retry": "— sẽ thử lại ở lần poll sau",

    "rv.filter_ph": "Lọc theo repo, PR hoặc từ khóa…",
    "btn.reload": "Tải lại",
    "rv.counts": "{shown} hiển thị · {errs} lỗi · {warns} cảnh báo",
    "empty.rv_filter": "Không có sự kiện khớp bộ lọc.",
    "empty.rv_none": "Chưa có sự kiện review nào.",
    "th.command": "Lệnh",
    "btn.retrigger": "chạy lại",
    "toast.needs_token": "Cần token để retrigger — dùng liên kết /retrigger",
    "toast.retriggered": "Đã gửi retrigger — {repo} #{pr}",
    "toast.retrigger_fail": "Gửi retrigger thất bại",

    "ev.recall_judge": "Recall & điểm judge", "ev.recall_judge.note": "các lần chạy pipeline thật, 24 gần nhất",
    "ev.recall_lbl": "Tỷ lệ recall", "ev.judge_lbl": "Điểm judge / 5",
    "empty.no_runs": "Chưa có lần chạy pipeline nào.", "empty.no_judge": "Chưa có điểm judge nào.",
    "ev.ledger": "Sổ cái các lần chạy", "ev.ledger.note": "{n} bản ghi",
    "th.run_at": "Thời điểm", "th.mode": "Chế độ", "th.cases": "Cases", "th.recall": "Recall",
    "th.p1": "P1", "th.fp": "FP", "th.judge": "Judge", "th.duration": "Thời lượng",
    "empty.eval_runs": "Chưa có lần chạy eval nào.",
    "ev.verdicts": "Kết quả verifier", "ev.verdicts.note": "giữ / loại / xác nhận theo file",
    "th.file": "File", "th.kept": "Giữ", "th.dropped": "Loại",
    "th.confirmed": "Xác nhận", "th.refuted": "Bác bỏ",
    "empty.case_files": "Không có file case verifier.",
    "ev.specs": "Spec suites", "ev.specs.note": "{n} đã đăng ký", "empty.specs": "Không có file spec.",
    "err.eval": "Không tải được dữ liệu eval",

    "bm.latest": "Lần chạy gần nhất",
    "bm.recall": "Recall", "bm.judge": "Judge", "bm.p1": "P1 bắt được",
    "bm.fp": "False positive", "bm.duration": "Thời lượng",
    "bm.delta": "so với lần trước",
    "bm.comparison": "So sánh các lần chạy", "bm.comparison.note": "delta so với lần chạy trước",
    "bm.best": "recall cao nhất",
    "empty.benchmark": "Chưa có lần chạy eval nào.",
    "bm.research": "Ghi chú nghiên cứu", "bm.research.note": "tiêu đề từ research/benchmark*.md",
    "th.title": "Tiêu đề", "th.size": "Kích thước",
    "empty.bench_files": "Không tìm thấy ghi chú benchmark nào.",
    "err.benchmark": "Không tải được dữ liệu benchmark",

    "lg.filter_ph": "Lọc — ví dụ: ERROR, Kondate, timeout",
    "lg.follow": "theo dõi", "lg.pause": "tạm dừng", "lg.resume": "tiếp tục",
    "lg.connecting": "đang kết nối…",
    "lg.errs": "{n} lỗi", "lg.warns": "{n} cảnh báo", "lg.lines": "{n} dòng",

    "set.groups.model": "Model & provider", "set.groups.github": "GitHub app",
    "set.groups.openai": "Endpoint OpenAI", "set.groups.review": "Pipeline review",
    "set.groups.skills": "Skills",
    "set.note_restart": "chế độ chỉ đọc — thay đổi cấu hình cần khởi động lại dịch vụ",
    "set.loading": "Đang tải cài đặt…", "empty.settings": "Không có cài đặt nào.",
    "err.settings": "Không tải được cài đặt",
  },
};

let lang = "en";
try { lang = localStorage.getItem("ui_lang") || "en"; } catch (e) { /* private mode */ }
if (!I18N[lang]) lang = "en";

const t = (k, vars) => {
  let s = (I18N[lang] && I18N[lang][k]) || I18N.en[k] || k;
  if (vars) for (const [a, b] of Object.entries(vars))
    s = s.split("{" + a + "}").join(String(b));
  return s;
};

function applyChrome() {
  document.querySelectorAll("[data-i18n]").forEach(el => {
    el.textContent = t(el.dataset.i18n);
  });
  const sel = $("#lang");
  if (sel && sel.value !== lang) sel.value = lang;
}
$("#lang").addEventListener("change", (e) => {
  lang = e.target.value;
  try { localStorage.setItem("ui_lang", lang); } catch (err) { /* ignore */ }
  applyChrome();
  route();
});

let sse = null, sseAlive = false, pollTimer = null, clockTimer = null, tickTimer = null;

/* Native-tooltip text for log levels (English only, per UI policy). */
const LVL_TITLES = {
  INFO: "Informational log",
  WARNING: "Something degraded but recovered or tolerated",
  ERROR: "Operation failed — check Stream tab",
};

/* ---------- utils ---------- */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtNum = (n) => n == null ? "—" : Number(n).toLocaleString();
const fmtPct = (n) => n == null ? "—" : (n <= 1 ? (n * 100).toFixed(0) : n.toFixed(0)) + "%";
const fmtDelta = (d) => d == null ? "—" :
  (d > 0 ? "+" : "") + (d * 100).toFixed(1) + "%";
const fmtDur = (s) => {
  if (s == null) return "—";
  s = Number(s);
  if (s < 60) return s.toFixed(0) + "s";
  if (s < 3600) return (s / 60).toFixed(1) + "m";
  return (s / 3600).toFixed(1) + "h";
};
const fmtBytes = (b) => b == null ? "—" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";
const fmtClock = (ts) => ts ? new Date(ts * 1000).toLocaleTimeString([], { hour12: false }) : "—";
const fmtVal = (v) => {
  if (v == null) return '<span class="faint">—</span>';
  if (Array.isArray(v)) return esc(v.map(x => String(x)).join(", ")) || '<span class="faint">—</span>';
  if (typeof v === "object") return `<span class="mono" style="font-size:11px">${esc(JSON.stringify(v))}</span>`;
  if (typeof v === "boolean") return `<span class="st ${v ? "st-run" : "st-idle"}">${v ? "true" : "false"}</span>`;
  return esc(String(v));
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
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .25s"; setTimeout(() => el.remove(), 260); }, 3600);
}

function setConn(state) {
  const pill = $("#conn");
  if (!pill) return;
  pill.className = "conn conn-" + state;
  $("#conn-text").textContent = t(state === "ok" ? "conn.ok" : state === "err" ? "conn.err" : "conn.wait");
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
  return `<div class="err-box">${esc(msg)} <span class="faint">${esc(t("err.retry"))}</span></div>`;
}

/* ---------- router ---------- */
function route() {
  const raw = location.hash.replace("#/", "") || "overview";
  const [r, qs] = raw.split("?");
  const name = titles[r] ? r : "overview";
  const params = new URLSearchParams(qs || "");
  applyChrome();
  document.querySelectorAll(".nav a").forEach(a =>
    a.classList.toggle("active", a.dataset.route === name));
  clearInterval(pollTimer); clearInterval(tickTimer); pollTimer = tickTimer = null;
  closeSSE();
  ({ overview: renderOverview, reviews: () => renderReviews(params), eval: renderEval,
     benchmark: renderBenchmark, logs: renderLogs, settings: renderSettings })[name]();
}
window.addEventListener("hashchange", route);

/* ---------- Now ---------- */
async function renderOverview() {
  view.innerHTML = head(t("page.overview"), t("page.overview.note")) +
    `<div class="panel"><div class="stats" id="ov-stats">${skel(4)}</div></div>` +
    panel(t("ov.queue"), t("ov.queue.note"), `<div id="ov-queue">${skel(3)}</div>`) +
    panel(t("ov.breakers"), t("ov.breakers.note"), `<div id="ov-breakers">${skel(4)}</div>`) +
    panel(t("ov.chain"), t("ov.chain.note"), `<div id="ov-chain">${skel(1)}</div>`) +
    panel(t("ov.events"), t("ov.events.note"), `<div id="ov-events">${skel(3)}</div>`);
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
      if (el && !el.dataset.loaded) el.innerHTML = errBox(t("err.api"));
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
    [t("stat.uptime"), fmtDur(ov.uptime_seconds), t("stat.pid", { pid: ov.pid }),
      "Wall-clock time since the service process started"],
    [t("stat.in_review"), active, t("stat.reruns", { n: pending }),
      "Reviews in flight plus reruns queued in the dispatch queue"],
    [t("stat.breakers_open"), open, t("stat.models", { n: c.models.length }),
      "Models currently in circuit-open cooldown after failures"],
    [t("stat.errors"), errs, fmtBytes(ov.log_size),
      "ERROR/CRITICAL lines counted in the tail of the service log"],
  ].map(([l, v, s, tip]) => `<div class="stat" title="${tip}"><span class="s-label">${l}</span>
      <span class="s-num ${l === t("stat.errors") && errs ? "bad" : ""}">${v}</span>
      <span class="s-sub">${s}</span></div>`).join("");
}

function renderQueue(q) {
  const el = $("#ov-queue"); if (!el) return;
  el.dataset.loaded = "1";
  if (!q.items.length) { el.innerHTML = empty(t("empty.queue")); return; }
  const now = Date.now() / 1000;
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.repo")}</th><th>${t("th.pr")}</th><th>${t("th.state")}</th><th>${t("th.elapsed")}</th><th>${t("th.rerun")}</th>
    </tr></thead><tbody>${q.items.map(i => {
      const pr = (i.api_url.match(/\/pulls\/(\d+)/) || [])[1] || "";
      return `<tr>
        <td class="mono nowrap">${esc(i.repo_full || i.key)}</td>
        <td class="mono">${pr ? "#" + esc(pr) : "—"}</td>
        <td><span class="st ${i.active ? "st-run" : "st-idle"}">${i.active ? t("st.running") : t("st.idle")}</span></td>
        <td class="mono nowrap" ${i.active ? `data-since="${now}"` : ""}>${i.active ? "0s" : "—"}</td>
        <td>${i.pending_run
          ? `<span class="st st-wait">${t("st.queued")}</span>` : `<span class="faint">—</span>`}</td>
      </tr>`;
    }).join("")}</tbody></table>`;
}

function renderBreakers(c) {
  const el = $("#ov-breakers"); if (!el) return;
  el.dataset.loaded = "1";
  if (!c.models.length) { el.innerHTML = empty(t("empty.breakers")); return; }
  el.innerHTML = c.models.slice(0, 14).map(m => {
    const pct = m.cooldown_seconds ? Math.min(100, (m.remaining_seconds / m.cooldown_seconds) * 100) : 0;
    return `<div class="breaker ${m.open ? "open" : "closed"}">
      <span class="b-name" title="${esc(m.model)}">${esc(m.model.replace(/^openai\//, ""))}</span>
      <span class="b-track"><span class="b-fill" style="width:${m.open ? pct : 100}%"></span></span>
      <span class="b-state" title="${m.open
        ? "Circuit open: model is in cooldown after failures; retries resume automatically"
        : "Circuit closed: model is healthy"}">${m.open ? `${t("st.queued")} ${fmtDur(m.remaining_seconds)}` : t("st.idle")}</span>
      <span class="b-kind" title="server = provider 5xx/timeout, quota = rate-limit quota exhausted">${esc(m.kind)}</span>
    </div>`;
  }).join("");
}

function renderChain(m) {
  const el = $("#ov-chain"); if (!el) return;
  el.dataset.loaded = "1";
  const links = [];
  if (m.primary) links.push(`<span class="link primary" title="Primary model — first choice for every LLM call">${esc(m.primary)}</span>`);
  (m.fallbacks || []).forEach((f, i) => links.push(`<span class="link" title="Fallback ${i + 1} — used when earlier models fail">${esc(f)}</span>`));
  el.innerHTML = links.length ? `<div class="chain">${links.join("")}</div>`
    : empty(t("empty.chain"));
}

function renderEvents(a) {
  const el = $("#ov-events"); if (!el) return;
  el.dataset.loaded = "1";
  const rows = (a.events || []).filter(e => e.level !== "DEBUG").slice(0, 10);
  el.innerHTML = !rows.length ? empty(t("empty.events"))
    : `<table class="tbl"><thead><tr><th>${t("th.when")}</th><th>${t("th.level")}</th><th>${t("th.event")}</th></tr></thead><tbody>${
      rows.map(e => `<tr>
        <td class="nowrap faint mono" style="font-size:11px">${esc(fmtClock(e.ts) || e.time.slice(11))}</td>
        <td><span class="lvl lvl-${e.level}">${e.level}</span></td>
        <td class="dim" style="max-width:520px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      </tr>`).join("")}</tbody></table>`;
}

/* ---------- Reviews ---------- */
async function renderReviews(params) {
  const q = params.get("q") || "";
  view.innerHTML = head(t("page.reviews"), t("page.reviews.note")) +
    `<div class="toolbar">
      <input id="rv-filter" type="search" placeholder="${esc(t("rv.filter_ph"))}" value="${esc(q)}" aria-label="Filter reviews">
      <span class="t-meta" id="rv-counts"></span>
      <button class="btn btn-ghost btn-sm" id="rv-refresh">${t("btn.reload")}</button>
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
    if (el && !el.dataset.loaded) el.innerHTML = errBox(t("err.api"));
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
  if (meta) meta.textContent = t("rv.counts", { shown: rows.length, errs, warns });
  if (!rows.length) { el.innerHTML = empty(q ? t("empty.rv_filter") : t("empty.rv_none")); return; }
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.when")}</th><th>${t("th.level")}</th><th>${t("th.repo")}</th><th>${t("th.pr")}</th><th>${t("th.command")}</th><th>${t("th.event")}</th><th></th>
    </tr></thead><tbody>${rows.slice(0, 80).map(e => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc(e.time.slice(5, 19).replace("T", " "))}</td>
      <td><span class="lvl lvl-${e.level}"${LVL_TITLES[e.level] ? ` title="${LVL_TITLES[e.level]}"` : ""}>${e.level}</span></td>
      <td class="mono nowrap">${esc(e.repo || "—")}</td>
      <td class="mono" title="Pull request number parsed from the webhook api_url">${e.pr ? "#" + esc(e.pr) : "—"}</td>
      <td class="dim">${esc(e.command || "—")}</td>
      <td class="dim" style="max-width:380px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
      <td class="nowrap">${e.repo && e.pr ? `<button class="btn btn-ghost btn-sm" title="Queue a fresh /review for this PR — coalesces if one is running" data-repo="${esc(e.repo)}" data-pr="${esc(e.pr)}">${t("btn.retrigger")}</button>` : ""}</td>
    </tr>`).join("")}</tbody></table>`;
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = () => retrigger(b.dataset.repo, b.dataset.pr, b));
}

async function retrigger(repo, pr, btn) {
  btn.disabled = true; btn.textContent = "…";
  try {
    const r = await fetch(`/retrigger?repo=${encodeURIComponent(repo)}&pr=${pr}`, { redirect: "manual" });
    if (r.status === 403) toast(t("toast.needs_token"), "err");
    else toast(t("toast.retriggered", { repo, pr }));
  } catch { toast(t("toast.retrigger_fail"), "err"); }
  btn.disabled = false; btn.textContent = t("btn.retrigger");
}

/* ---------- Eval ---------- */
async function renderEval() {
  view.innerHTML = head(t("page.eval"), t("page.eval.note")) +
    panel(t("ev.recall_judge"), t("ev.recall_judge.note"), `<div class="toolbar" style="margin-bottom:8px">
        <div style="flex:1;min-width:280px"><div class="faint" style="font-size:12px;margin-bottom:4px">${t("ev.recall_lbl")}</div><div id="ev-recall" class="bars"></div></div>
        <div style="flex:1;min-width:280px"><div class="faint" style="font-size:12px;margin-bottom:4px">${t("ev.judge_lbl")}</div><div id="ev-judge" class="bars"></div></div>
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
    $("#ev-runs").innerHTML = errBox(t("err.eval"));
  }
}

function renderEvalData(d) {
  const runs = (d.runs || []).filter(r => r.kind === "run");
  const recent = runs.slice(-24);
  const bars = (vals, fmt, tips) => {
    const max = Math.max(...vals.map(v => v ?? 0), 0.001);
    const step = Math.ceil(vals.length / 8);
    return `<div class="bars">${vals.map((v, i) =>
      `<div class="bar-col"${tips && tips[i] ? ` title="${esc(tips[i])}"` : ""}><div class="bar ${i === vals.length - 1 ? "latest" : ""}" style="height:${Math.max(2, ((v ?? 0) / max) * 100)}%"></div><span class="bar-x">${i % step === 0 ? fmt(v) : ""}</span></div>`).join("")}</div>`;
  };
  const runTip = (r, label, v) =>
    `${(r.run_at || "").slice(5, 19).replace("T", " ")}: ${label} ${v}`;
  const rEl = $("#ev-recall"), jEl = $("#ev-judge");
  if (rEl) rEl.innerHTML = recent.length ? bars(recent.map(r => r.recall_rate), v => fmtPct(v),
      recent.map(r => runTip(r, "recall", fmtPct(r.recall_rate)))) : empty(t("empty.no_runs"));
  if (jEl) jEl.innerHTML = recent.length ? bars(recent.map(r => r.judge_score), v => (v ?? 0).toFixed(1),
      recent.map(r => runTip(r, "judge", (r.judge_score ?? 0).toFixed(1)))) : empty(t("empty.no_judge"));

  $("#ev-runs").innerHTML = panel(t("ev.ledger"), t("ev.ledger.note", { n: runs.length }),
    runs.length ? `<table class="tbl"><thead><tr>
      <th>${t("th.run_at")}</th><th>${t("th.mode")}</th><th>${t("th.cases")}</th>
      <th title="Fraction of seeded true-positive bugs the reviewer caught">${t("th.recall")}</th>
      <th title="Severity-P1 bugs caught / total seeded">${t("th.p1")}</th>
      <th title="False-positive findings emitted">${t("th.fp")}</th>
      <th title="LLM judge score out of 5">${t("th.judge")}</th>
      <th title="Wall-clock duration of the eval run">${t("th.duration")}</th>
    </tr></thead><tbody>${[...runs].reverse().slice(0, 40).map(r => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}</td>
      <td class="dim">${esc(r.mode || "—")}</td>
      <td class="num">${fmtNum(r.total_cases)}</td>
      <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
      <td class="num">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
      <td class="num">${fmtNum(r.false_positives)}</td>
      <td class="num">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
      <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
    </tr>`).join("")}</tbody></table>` : empty(t("empty.eval_runs")));

  const cases = d.case_files || [];
  $("#ev-cases").innerHTML = panel(t("ev.verdicts"), t("ev.verdicts.note"),
    cases.length ? `<table class="tbl"><thead><tr><th>${t("th.file")}</th><th>${t("th.cases")}</th><th>${t("th.kept")}</th><th>${t("th.dropped")}</th><th>${t("th.confirmed")}</th><th>${t("th.refuted")}</th></tr></thead><tbody>${[...cases].reverse().slice(0, 20).map(c => {
      const s = c.stats || {};
      return `<tr><td class="mono" style="font-size:11.5px">${esc(c.file)}</td><td class="num">${s.cases ?? "—"}</td><td class="num">${fmtNum(s.kept)}</td><td class="num dim">${fmtNum(s.dropped)}</td><td class="num" style="color:var(--ok)">${fmtNum(s.confirmed)}</td><td class="num dim">${fmtNum(s.refuted)}</td></tr>`;
    }).join("")}</tbody></table>` : empty(t("empty.case_files")));

  const specs = d.specs || [];
  $("#ev-specs").innerHTML = panel(t("ev.specs"), t("ev.specs.note", { n: specs.length }),
    specs.length ? `<div class="chain">${specs.map(s => `<span class="link" title="Eval spec suite — structured cases run by evals/runner.py">${esc(s.name)}</span>`).join("")}</div>`
      : empty(t("empty.specs")));
}

/* ---------- Benchmark ---------- */
async function renderBenchmark() {
  view.innerHTML = head(t("page.benchmark"), t("page.benchmark.note")) +
    `<div class="panel"><div class="stats" id="bm-stats">${skel(5)}</div></div>` +
    `<div id="bm-compare">${skel(5)}</div>` +
    `<div id="bm-research">${skel(3)}</div>`;
  try {
    const [d, b] = await Promise.all([api("/eval"), api("/benchmarks")]);
    setConn("ok");
    renderBenchmarkData(d, b);
  } catch (e) {
    setConn("err");
    $("#bm-compare").innerHTML = errBox(t("err.benchmark"));
    $("#bm-research").innerHTML = "";
  }
}

function renderBenchmarkData(d, b) {
  const runs = ((d.runs || []).filter(r => r.kind === "run"));
  const latest = runs[runs.length - 1] || null;
  const prev = runs.length > 1 ? runs[runs.length - 2] : null;

  const stat = (label, val, sub) =>
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num">${val}</span><span class="s-sub">${sub || ""}</span></div>`;
  const delta = (cur, old) => {
    if (cur == null || old == null) return '<span class="faint">—</span>';
    const dv = cur - old;
    const cls = dv > 0.0001 ? "st-run" : dv < -0.0001 ? "st-err" : "st-idle";
    const sign = dv > 0 ? "+" : "";
    return `<span class="st ${cls}">${sign}${(dv * 100).toFixed(1)}pt</span>`;
  };
  $("#bm-stats").className = "stats";
  $("#bm-stats").innerHTML = latest ? [
    stat(t("bm.recall"), fmtPct(latest.recall_rate), delta(latest.recall_rate, prev?.recall_rate)),
    stat(t("bm.judge"), latest.judge_score == null ? "—" : latest.judge_score.toFixed(2),
         prev ? delta(latest.judge_score, prev.judge_score) : ""),
    stat(t("bm.p1"), `${fmtNum(latest.caught_p1)}/${fmtNum(latest.total_p1)}`,
         prev ? delta(latest.caught_p1 / (latest.total_p1 || 1), prev.caught_p1 / (prev.total_p1 || 1)) : ""),
    stat(t("bm.fp"), fmtNum(latest.false_positives),
         prev && latest.false_positives != null && prev.false_positives != null
           ? `<span class="st ${latest.false_positives <= prev.false_positives ? "st-run" : "st-err"}">${latest.false_positives - prev.false_positives >= 0 ? "+" : ""}${latest.false_positives - prev.false_positives}</span>` : ""),
    stat(t("bm.duration"), fmtDur(latest.duration_seconds),
         esc((latest.run_at || "").slice(0, 19).replace("T", " "))),
  ].join("") : empty(t("empty.benchmark"));

  // comparison table — newest first, delta vs the run before it
  const rows = [...runs].reverse().slice(0, 30);
  const recalls = runs.map(r => r.recall_rate).filter(v => v != null);
  const bestRecall = recalls.length ? Math.max(...recalls) : null;
  $("#bm-compare").innerHTML = panel(t("bm.comparison"), t("bm.comparison.note"),
    rows.length ? `<table class="tbl"><thead><tr>
      <th>${t("th.run_at")}</th><th>${t("th.mode")}</th><th>${t("th.cases")}</th>
      <th>${t("th.recall")}</th><th>Δ</th><th>${t("th.judge")}</th><th>Δ</th>
      <th>${t("th.p1")}</th><th>${t("th.fp")}</th><th>${t("th.duration")}</th>
    </tr></thead><tbody>${rows.map((r, i) => {
      const idx = runs.indexOf(r);
      const older = idx > 0 ? runs[idx - 1] : null;
      const isBest = bestRecall != null && r.recall_rate === bestRecall;
      return `<tr${isBest ? ` title="${t("bm.best")}"` : ""}>
        <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}${isBest ? ` <span class="st st-run" title="Best recall across recorded runs">★</span>` : ""}</td>
        <td class="dim">${esc(r.mode || "—")}</td>
        <td class="num">${fmtNum(r.total_cases)}</td>
        <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
        <td class="num" title="Change vs previous recorded run">${older ? delta(r.recall_rate, older.recall_rate) : '<span class="faint">—</span>'}</td>
        <td class="num">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
        <td class="num" title="Change vs previous recorded run">${older ? delta(r.judge_score, older.judge_score) : '<span class="faint">—</span>'}</td>
        <td class="num">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
        <td class="num">${fmtNum(r.false_positives)}</td>
        <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
      </tr>`;
    }).join("")}</tbody></table>` : empty(t("empty.benchmark")));

  const files = (b && b.files) || [];
  $("#bm-research").innerHTML = panel(t("bm.research"), t("bm.research.note"),
    files.length ? `<table class="tbl"><thead><tr><th>${t("th.file")}</th><th>${t("th.title")}</th><th>${t("th.size")}</th></tr></thead><tbody>${files.map(f => `<tr>
      <td class="mono nowrap" style="font-size:11.5px">${esc(f.file)}</td>
      <td class="dim">${esc(f.title || "—")}</td>
      <td class="num dim nowrap">${fmtBytes(f.size)}</td>
    </tr>`).join("")}</tbody></table>` : empty(t("empty.bench_files")));
}

/* ---------- Settings ---------- */
const SETTING_FALLBACK = "Configuration value — changes require service restart";
const SETTING_HINTS = {
  model: "Primary LLM model used for review calls",
  fallback_models: "Ordered fallback models tried when earlier ones fail",
  model_weak: "Cheaper model used for lightweight tasks",
  ai_timeout: "Per-call LLM timeout in seconds; free-tier models need ~300",
  http_request_timeout: "HTTP timeout for outbound API requests",
  num_retries: "Retries per failed LLM call before falling back",
  retry_same_model_on_timeout: "Retry the same model after a timeout",
  retry_same_model_on_length: "Retry the same model after a length error",
  response_language: "Language used for review output",
  log_level: "Minimum log level emitted by the service",
  max_output_tokens: "Maximum tokens requested per LLM response",
  deployment_type: "GitHub integration mode: app or actions",
  app_id: "GitHub App ID used for webhook authentication",
  installation_id: "GitHub App installation ID on the target account",
  api_base: "Base URL of the OpenAI-compatible API endpoint",
  enable_large_pr_chunking: "Split oversized PR diffs into chunks for review",
  max_number_of_calls: "Maximum LLM calls allowed per review run",
  semantic_chunking: "Group diff hunks semantically before review",
  chunk_prior_findings_summary: "Summarize prior findings when chunking",
  business_logic_pass_enabled: "Extra pass checking business-logic regressions",
  business_logic_pass_model: "Model used for the business-logic pass",
  business_logic_pass_timeout_seconds: "Timeout for the business-logic pass",
  business_logic_pass_repo_context_max_chars: "Max repo context chars for the pass",
  business_logic_pass_max_chunks: "Max chunks the business-logic pass reviews",
  finding_verification_enabled: "Verify emitted findings before publishing",
  finding_verification_batch_size: "Findings verified per batch",
  finding_verification_timeout_seconds: "Timeout per verification batch",
  finding_verification_total_timeout_seconds: "Total timeout for verification",
  learnings_enabled: "Capture repo learnings and inject them into reviews",
  learnings_max_chars: "Max characters of learnings injected per review",
  inline_key_issues: "Post key issues as inline PR comments",
  persistent_inline_comments: "Keep inline comments across review runs",
  num_max_findings: "Maximum findings reported per review",
  enable_review_skip: "Skip review when the diff is trivial",
  final_update_message: "Message posted when the review finishes",
  enable_intro_text: "Post an intro comment on the PR",
  enable_help_text: "Post a help/usage comment on the PR",
  enable_review_coverage_footer: "Append a coverage footer to the review",
  require_risk_assessment: "Require a risk assessment in the review",
  require_merge_recommendation: "Require a merge recommendation",
  require_failure_modes: "Require listed failure modes in the review",
  review_dimensions_enabled: "Enable per-dimension review checks",
  enabled: "Enable this feature group",
  paths: "Paths/globs this feature applies to",
  max_skills_tokens: "Token budget for skills context",
};
async function renderSettings() {
  const groupNames = {
    model: t("set.groups.model"), github: t("set.groups.github"),
    openai: t("set.groups.openai"), review: t("set.groups.review"),
    skills: t("set.groups.skills"),
  };
  view.innerHTML = head(t("page.settings"), t("page.settings.note")) +
    `<div id="set-body">${skel(6)}</div>`;
  try {
    const d = await api("/settings");
    setConn("ok");
    const groups = d.groups || [];
    $("#set-body").innerHTML = groups.length ? groups.map(g =>
      `<div class="panel"><div class="panel-head">
        <span class="panel-title">${esc(groupNames[g.section] || g.section)}</span>
        <span class="panel-note">${esc(t("set.note_restart"))}</span></div>
        <div class="panel-body"><dl class="set-grid">${(g.fields || []).map(f =>
          `<dt title="${esc(SETTING_HINTS[f.key] || SETTING_FALLBACK)}">${esc(f.key)}</dt><dd>${fmtVal(f.value)}</dd>`).join("")}</dl></div></div>`
    ).join("") : empty(t("empty.settings"));
  } catch (e) {
    setConn("err");
    $("#set-body").innerHTML = errBox(t("err.settings"));
  }
}

/* ---------- Stream ---------- */
function renderLogs() {
  view.innerHTML = head(t("page.logs"), t("page.logs.note")) +
    `<div class="stream">
      <div class="stream-bar">
        <input id="log-filter" type="search" placeholder="${esc(t("lg.filter_ph"))}" aria-label="Filter logs" title="Case-insensitive substring filter over the visible buffer">
        <label title="Auto-scroll to newest lines"><input type="checkbox" id="log-autoscroll" checked> ${t("lg.follow")}</label>
        <button class="btn btn-ghost btn-sm" id="log-pause" title="Pause/resume rendering — stream keeps buffering">${t("lg.pause")}</button>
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
  if (b) b.textContent = t(logPaused ? "lg.resume" : "lg.pause");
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

/* ---------- chrome ---------- */
function tickClock() { const el = $("#clock"); if (el) el.textContent = new Date().toLocaleTimeString([], { hour12: false }); }
$("#refresh").onclick = () => route();
document.addEventListener("keydown", (e) => {
  if ((e.key === "r" || e.key === "R") && !/input|textarea|select/i.test(document.activeElement.tagName)) route();
});
tickClock(); clockTimer = setInterval(tickClock, 1000);
route();
setInterval(() => { if (!sseAlive && !pollTimer) setConn("err"); }, 30000);
