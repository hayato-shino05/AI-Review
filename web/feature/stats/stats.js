/* feature/stats.js — split from app.js */
"use strict";

/* ---------- Stats ---------- */
async function renderStatsView() {
  _stFull = null; _stSig = "";   // fresh mount — force the render branch
  view.innerHTML = head(t("page.stats"), t("page.stats.note")) +
    `<div id="st-body">${skel(6)}</div>`;
  pollTimer = pollEvery(loadStatsView, 30000);
  loadStatsView();
}

/* Compact analytics covers KPIs/trends; the detail tables (per_repo,
   per_author, per_model, findings_by_file) come from the full payload,
   fetched when the compact signature changes or every ST_FULL_REFRESH_MS,
   since detail rows can drift while the compact sig stays identical. */
let _stFull = null, _stSig = "", _stFullTs = 0;
const ST_FULL_REFRESH_MS = 120000;  // compact sig misses detail drift — refetch full on a slow cadence

async function loadStatsView() {
  const host = $("#st-body"); if (!host) return;
  let d = null;
  try { d = await api("/analytics?compact=true"); } catch (e) { d = null; }
  if (!host.isConnected) return;   // view changed while fetching
  if (!d) {
    setConn("err");
    host.innerHTML = errBox(t("err.stats")) + empty(t("stats.empty"));
    return;
  }
  setConn("ok");
  const sig = JSON.stringify({ ...d, time: 0 });
  if (!_stFull || sig !== _stSig || Date.now() - _stFullTs > ST_FULL_REFRESH_MS) {
    try { _stFull = await api("/analytics"); } catch (e) { /* keep previous */ }
    if (!host.isConnected) return;   // view changed while fetching
    _stFullTs = Date.now();
    _stSig = sig;
    const merged = _stFull
      ? { ...d, per_repo: _stFull.per_repo, per_author: _stFull.per_author,
          per_model: _stFull.per_model,
          findings_by_file: _stFull.findings_by_file }
      : d;
    host.innerHTML = renderStatsData(merged) + statsFindingsPanel() +
      `<div id="st-memory">${skel(3)}</div>`;
    bindStatsFindings();
    bindStatPagers();
    loadMemoryPanel();
    return;
  }
  // Unchanged analytics: skip the full re-render, keep side panels fresh.
  loadStatsFindings();
  loadMemoryPanel();
}

/* ---------- Stats: repo memory (learnings + feedback tail) ---------- */
async function loadMemoryPanel() {
  const host = $("#st-memory"); if (!host) return;
  let d = null;
  try { d = await api("/memory"); } catch (e) { d = null; }
  if (!host.isConnected) return;   // view changed while fetching
  host.innerHTML = renderMemoryPanel(d);
}

function renderMemoryPanel(d) {
  if (d === null) return "";   // endpoint absent on older backends — hide
  const repos = Array.isArray(d.repos) ? d.repos : [];
  const body = repos.length ? repos.map(r => {
    const items = (r.learnings || []).map(l => {
      const tag = l.kind || l.sentiment || "";
      const meta = [l.author, l.path].filter(Boolean).join(" · ");
      const when = l.ts ? String(l.ts).slice(0, 16).replace("T", " ") : "";
      return `<div class="mem-item">
        <div class="mem-head">
          ${tag ? `<span class="mem-tag">${esc(tag)}</span>` : ""}
          <span class="faint mono" style="font-size:11px">${esc([when, meta].filter(Boolean).join(" · "))}</span>
        </div>
        <div class="mem-text">${esc(l.reply_text || l.summary || "")}</div>
      </div>`;
    }).join("");
    return `<details class="mem-repo"><summary>
        <span class="mono" style="font-size:12px">${esc(r.repo)}</span>
        <span class="faint" style="font-size:12px">${esc(t("stats.memory.count", { n: r.count ?? (r.learnings || []).length }))}</span>
      </summary><div class="mem-list">${items}</div></details>`;
  }).join("") : `<div class="faint" style="padding:4px 0">${esc(t("stats.memory.empty"))}</div>`;
  const fb = Array.isArray(d.feedback_tail) ? d.feedback_tail : [];
  const fbBody = fb.length ? `<div style="margin-top:12px;border-top:1px solid var(--line);padding-top:10px">
      <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("stats.memory.fb"))}</div>
      ${fb.map(f => `<div class="mem-item">
        <div class="mem-head">
          ${f.verdict ? `<span class="mem-tag">${esc(f.verdict)}</span>` : ""}
          <span class="faint mono" style="font-size:11px">${esc([f.repo, f.pr_url].filter(Boolean).join(" · "))}</span>
        </div>
        <div class="mem-text">${esc(f.finding || f.distilled_invariant || f.evidence || "")}</div>
      </div>`).join("")}</div>` : "";
  return panel(t("stats.memory"), t("stats.memory.note", { n: repos.length }),
    body + fbBody);
}

const ST_SEV_KEYS = ["p0", "p1", "p2", "p3"];
const statCell = (v) => v == null ? '<span class="faint">—</span>' : `<span class="mono">${esc(v)}</span>`;
const fmtLastSeen = (v) => {
  if (v == null) return null;
  if (typeof v === "number") return fmtClock(v);
  const s = String(v);
  const p = Date.parse(s);
  return Number.isNaN(p) ? s.slice(0, 16) : new Date(p).toISOString().slice(0, 16).replace("T", " ");
};

function statsSparkline(trend) {
  if (!trend.length) return "";
  const max = Math.max(...trend.map(x => x.count || 0), 1);
  const step = Math.ceil(trend.length / 10) || 1;
  return `<div class="faint" style="font-size:12px;margin-bottom:6px" title="${esc(t("tip.stats_trend"))}">${t("stats.trend")}</div>
    <div class="bars" style="height:48px">${trend.map((x, i) =>
      `<div class="bar-col" title="${esc(x.date)}: ${fmtNum(x.count)}"><div class="bar ${i === trend.length - 1 ? "latest" : ""}" style="height:${Math.max(2, ((x.count || 0) / max) * 100)}%"></div><span class="bar-x">${i % step === 0 ? esc(String(x.date || "").slice(5)) : ""}</span></div>`).join("")}</div>`;
}

const _stPg = { day: 0, repo: 0, model: 0, author: 0 };
const _statTblFns = {};   // table key -> () => inner html, rebuilt per renderStatsData
const _statTblTotals = {};

function regStatTbl(key, headHtml, rowsFor, total) {
  _statTblTotals[key] = total;
  _statTblFns[key] = () => {
    const w = pageWin(total, _stPg[key]); _stPg[key] = w.p;
    return `<table class="tbl"><thead><tr>${headHtml}</tr></thead><tbody>${rowsFor(w)}</tbody></table>` +
      pagerHtml(total, _stPg[key]);
  };
  return `<div id="st-tbl-${key}">${_statTblFns[key]()}</div>`;
}

function bindStatPagers() {
  for (const key of Object.keys(_statTblFns)) {
    bindPager(document.getElementById("st-tbl-" + key), _statTblTotals[key],
      () => _stPg[key], p => { _stPg[key] = p; },
      () => { const el = document.getElementById("st-tbl-" + key); if (el) el.innerHTML = _statTblFns[key](); });
  }
}

function renderStatsData(d) {
  for (const k of Object.keys(_statTblFns)) delete _statTblFns[k];
  for (const k of Object.keys(_statTblTotals)) delete _statTblTotals[k];
  const stat = (label, val, sub) =>
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num" style="font-size:20px">${val}</span><span class="s-sub">${sub || ""}</span></div>`;
  const sev = d.findings_by_severity || {};
  const sevItems = ST_SEV_KEYS.filter(k => Number(sev[k]) > 0);
  const sevSummary = sevItems.length
    ? `<div style="display:flex;gap:14px;flex-wrap:wrap;align-items:center">${sevItems.map(k =>
        `<span style="display:inline-flex;gap:6px;align-items:center">${sevBadge(k)}<b class="mono">${fmtNum(sev[k])}</b></span>`).join("")}</div>`
    : `<span class="faint">${esc(t("an.findings_none"))}</span>`;

  // findings panel: trend sparkline + per-file table, severity summary as fallback
  const trend = Array.isArray(d.findings_trend) ? d.findings_trend : [];
  const byFile = Array.isArray(d.findings_by_file) ? d.findings_by_file : [];
  const findingsBody = statsSparkline(trend) +
    (byFile.length
      ? `<table class="tbl" style="margin-top:${trend.length ? "10px" : "0"}"><thead><tr>
          <th>${t("th.file")}</th><th>${t("stats.count")}</th>
          <th title="${esc(t("tip.stats_by_file"))}">${t("th.sev")}</th>
        </tr></thead><tbody>${byFile.map(f => `<tr>
          <td class="mono" style="font-size:11.5px" title="${esc(f.file)}">${esc(f.file)}</td>
          <td class="num">${fmtNum(f.count)}</td>
          <td>${sevBadge(f.worst_severity)}</td>
        </tr>`).join("")}</tbody></table>`
      : (trend.length ? `<div style="margin-top:10px">${sevSummary}</div>` : sevSummary));

  // reviews per day — area chart primary, paginated table in a collapsible
  const days = Array.isArray(d.reviews_per_day) ? d.reviews_per_day : [];
  const dayLabels = days.map(x => x.date);
  const dayVals = days.map(x => _num(x.count));
  const perDay = panel(t("an.per_day"), "",
    `<div style="padding:6px 0 2px">${lineChart({
      labels: dayLabels, series: [{ values: dayVals }],
      height: 160, fmt: fmtNum, aria: t("an.per_day") })}</div>` +
    (days.length ? `<details class="chart-data"><summary>${esc(t("chart.show_table"))}</summary>` +
      `<div style="padding-top:10px">${regStatTbl("day",
        `<th>${t("th.when")}</th><th>${t("stats.count")}</th>`,
        w => days.slice(w.start, w.end).map(x => `<tr>
          <td class="mono nowrap">${esc(x.date)}</td>
          <td class="num">${fmtNum(x.count)}</td>
        </tr>`).join(""), days.length)}</div></details>` : ""));

  // per repository — new per_repo rows, minimal fallback from top_repos
  const repos = Array.isArray(d.per_repo) && d.per_repo.length ? d.per_repo
    : (Array.isArray(d.top_repos) ? d.top_repos : []).map(r => ({ repo: r.repo, reviews: r.count }));
  const repoHead = `<th title="${esc(t("tip.stats_repo"))}">${t("th.repo")}</th>
        <th>${t("an.reviews")}</th><th>${t("an.success")}</th><th>${t("an.avg_dur")}</th>
        <th>${t("th.findings")}</th><th>${t("th.p0")}</th><th>${t("th.p1")}</th>
        <th>${t("th.p2")}</th><th>${t("th.p3")}</th><th>${t("th.last")}</th>`;
  const repoRow = r => `<tr>
        <td class="mono nowrap" style="font-size:11.5px" title="${esc(r.repo)}">${esc(r.repo)}</td>
        <td class="num">${fmtNum(r.reviews)}</td>
        <td class="num">${fmtPct(r.success_rate)}</td>
        <td class="num dim nowrap">${fmtDur(r.avg_duration_s)}</td>
        <td class="num">${fmtNum(r.findings_total)}</td>
        <td class="num dim">${fmtNum(r.p0)}</td>
        <td class="num dim">${fmtNum(r.p1)}</td>
        <td class="num dim">${fmtNum(r.p2)}</td>
        <td class="num dim">${fmtNum(r.p3)}</td>
        <td class="faint nowrap" style="font-size:11px">${statCell(fmtLastSeen(r.last_seen))}</td>
      </tr>`;
  const perRepo = panel(t("stats.per_repo"), "",
    repos.length ? regStatTbl("repo", repoHead, w => repos.slice(w.start, w.end).map(repoRow).join(""), repos.length)
    : `<span class="faint">—</span>`);

  // per model — new per_model rows, fallback to model_usage counts
  const models = Array.isArray(d.per_model) && d.per_model.length ? d.per_model
    : Object.entries(d.model_usage || {}).map(([model, calls]) => ({ model, calls }));
  const modelRow = m => `<tr>
        <td class="mono" style="font-size:11.5px" title="${esc(m.model)}">${esc(m.model)}</td>
        <td class="num">${fmtNum(m.calls)}</td>
        <td class="num">${fmtNum(m.failures)}</td>
        <td class="num dim nowrap">${fmtDur(m.avg_duration_s)}</td>
        <td class="num">${fmtNum(m.findings_total)}</td>
      </tr>`;
  const perModel = panel(t("stats.per_model"), "",
    models.length ? regStatTbl("model",
      `<th title="${esc(t("tip.stats_model"))}">${t("th.model")}</th>
        <th>${t("stats.calls")}</th><th>${t("stats.failures")}</th>
        <th>${t("an.avg_dur")}</th><th>${t("th.findings")}</th>`,
      w => models.slice(w.start, w.end).map(modelRow).join(""), models.length)
    : `<span class="faint">—</span>`);

  // per author — absent on old backends / runs without author metadata
  const authors = Array.isArray(d.per_author) ? d.per_author : [];
  const authorRow = a => {
    const rate = a && a.reviews ? (Number(a.successes) || 0) / Number(a.reviews) : null;
    return `<tr>
          <td class="mono" style="font-size:11.5px">${esc((a && a.author) || "—")}</td>
          <td class="num">${fmtNum(a && a.reviews)}</td>
          <td class="num">${fmtPct(rate)}</td>
          <td class="num">${fmtNum(a && a.findings_total)}</td>
          <td class="num dim">${fmtNum(a && a.p0)}</td>
          <td class="num dim">${fmtNum(a && a.p1)}</td>
          <td class="num dim">${fmtNum(a && a.p2)}</td>
          <td class="num dim">${fmtNum(a && a.p3)}</td>
          <td class="faint nowrap" style="font-size:11px">${statCell(fmtLastSeen(a && a.last_seen))}</td>
        </tr>`;
  };
  const perAuthor = panel(t("stats.per_author"), "",
    authors.length ? regStatTbl("author",
      `<th title="${esc(t("tip.stats_author"))}">${t("rv.pr.author")}</th>
        <th>${t("an.reviews")}</th><th>${t("an.success")}</th>
        <th>${t("th.findings")}</th>
        <th>${t("th.p0")}</th><th>${t("th.p1")}</th><th>${t("th.p2")}</th><th>${t("th.p3")}</th>
        <th>${t("th.last")}</th>`,
      w => authors.slice(w.start, w.end).map(authorRow).join(""), authors.length)
    : `<div class="faint" style="padding:4px 0">${esc(t("stats.author_none"))}</div>`);

  // resolution — merged/closed PRs joined to their last review (absent on old backends)
  const res = (d && d.resolution) || null;
  const resolution = res ? panel(t("stats.resolution"), t("tip.stats_resolution"),
    `<div class="stats" style="border-bottom:0">
      ${stat(t("stats.merged"), fmtNum(res.merged_prs))}
      ${stat(t("stats.closed"), fmtNum(res.closed_prs))}
      ${stat(t("stats.findings_at_close"), fmtNum(res.avg_findings_on_merged))}
      ${stat(t("stats.score_at_close"), res.score_on_merged == null ? "—" : Number(res.score_on_merged).toFixed(1))}
    </div>`)
    : "";

  // outdated rate — absent on old backends / runs without tracked findings
  const od = (d && d.outdated) || null;
  const odSub = od && od.total ? `${fmtNum(od.resolved)}/${fmtNum(od.total)}` : "";
  const odRate = od && od.rate != null ? fmtPct(od.rate) : "—";

  // acceptance analytics (Graphite parity): addressed-fraction trend from the
  // per-run outdated metric, per-category finding mix, and 👍/👎 reaction votes
  const accTrend = Array.isArray(d.acceptance_trend) ? d.acceptance_trend : [];
  const accRes = accTrend.reduce((s, x) => s + (_num(x.resolved) || 0), 0);
  const accTot = accTrend.reduce((s, x) => s + (_num(x.total) || 0), 0);
  const cats = Array.isArray(d.findings_by_category) ? d.findings_by_category : [];
  const rx = (d && d.reactions) || null;
  const acceptance = (accTot || cats.length || (rx && rx.records))
    ? panel(t("stats.acceptance"), t("tip.stats_acceptance"),
      `<div class="stats" style="border-bottom:0">
        ${stat(t("stats.acc_rate"), accTot ? fmtPct(accRes / accTot) : "—",
          `${fmtNum(accRes)}/${fmtNum(accTot)}`)}
        ${stat(t("stats.acc_latest"), accTrend.length && accTrend[accTrend.length - 1].rate != null
          ? fmtPct(accTrend[accTrend.length - 1].rate) : "—")}
        ${rx && rx.records ? stat(t("stats.reactions"),
          `+${fmtNum(rx.positive)} / −${fmtNum(rx.negative)}`,
          `${fmtNum(rx.records)} ${t("stats.reaction_records")}`) : ""}
      </div>` +
      (accTrend.length
        ? `<div style="padding:6px 0 2px">${lineChart({
            labels: accTrend.map(x => x.date),
            series: [{ values: accTrend.map(x => _num(x.rate)) }],
            height: 120, fmt: fmtPct, aria: t("stats.acceptance") })}</div>` : "") +
      (cats.length
        ? `<div style="display:flex;gap:8px;flex-wrap:wrap;padding:8px 0">${cats.map(c =>
            `<span class="vchip">${esc(c.category)} · ${fmtNum(c.count)}</span>`).join("")}</div>` : ""))
    : "";

  // quality gate + A-E ratings (SonarQube parity): only rendered once run
  // records carry gate_status/ratings — absent on older backends.
  const q = (d && d.quality) || null;
  const ratingDist = q && q.ratings ? Object.entries(q.ratings).map(([qual, dist]) => {
    const letters = Object.entries(dist || {}).map(([L, n]) => `${L}·${fmtNum(n)}`).join(" ");
    return letters ? `<span class="vchip" title="${esc(qual)}">${esc(qual.slice(0, 3))} ${esc(letters)}</span>` : "";
  }).join("") : "";
  const quality = q
    ? panel(t("stats.quality"), t("tip.stats_quality"),
      `<div class="stats" style="border-bottom:0">
        ${stat(t("stats.gate_pass"), q.pass_rate != null ? fmtPct(q.pass_rate) : "—",
          `${fmtNum(q.passed)}/${fmtNum(q.evaluated)}`)}
        ${stat(t("stats.gate_failed"), fmtNum(q.failed))}
        ${q.skipped ? stat(t("stats.gate_skipped"), fmtNum(q.skipped)) : ""}
      </div>` +
      (ratingDist ? `<div style="display:flex;gap:8px;flex-wrap:wrap;padding:8px 0 2px">${ratingDist}</div>` : ""))
    : "";

  const cmds = Array.isArray(d.per_command) ? d.per_command : [];
  const outs = Array.isArray(d.per_outcome) ? d.per_outcome : [];
  const errs = Array.isArray(d.top_errors) ? d.top_errors : [];
  const smallTbl = (title, rows, cols) => rows.length
    ? panel(title, "", `<table class="tbl"><thead><tr>${cols.map(c =>
        `<th${c.tip ? ` title="${esc(t(c.tip))}"` : ""}>${t(c.label)}</th>`).join("")}</tr></thead><tbody>${rows.map(r =>
        `<tr>${cols.map(c => `<td class="${c.num ? "num" : ""}">${c.html(r)}</td>`).join("")}</tr>`).join("")}</tbody></table>`)
    : "";
  const tail =
    smallTbl(t("stats.commands"), cmds, [
      { label: "th.command", html: r => statCell(r.command) },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]) +
    smallTbl(t("stats.outcomes"), outs, [
      { label: "rv.outcome", html: r => esc(r.outcome || "—") },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]) +
    smallTbl(t("stats.top_errors"), errs, [
      { label: "th.error", html: r => `<span class="dim" style="display:inline-block;max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom" title="${esc(r.error)}">${esc(r.error)}</span>` },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]);

  // KPI cards — deltas compare last 7 days vs the 7 before (14-day window)
  const tk = hasTokenData(d) ? d.tokens : null;
  const tkTotals = tk ? (tk.totals || {}) : {};
  const tkTotal = tk
    ? (_num(tkTotals.total_tokens) || (_num(tkTotals.prompt_tokens) || 0) + (_num(tkTotals.completion_tokens) || 0))
    : 0;
  const tkDayVals = tk
    ? (Array.isArray(tk.per_day) ? tk.per_day : []).map(_tokDayVal)
    : [];
  const fVals = trend.map(x => _num(x.count));
  const kpis = `<div class="panel kpi-panel"><div class="kpi-grid">
      ${kpiCard({ label: t("an.reviews"), value: fmtNum(d.reviews_total),
        delta: winDelta(dayVals), spark: sparkline(dayVals) })}
      ${kpiCard({ label: t("an.success"), value: fmtPct(d.success_rate),
        sub: `${fmtNum(d.failures)} ${t("stats.failed")}` })}
      ${kpiCard({ label: t("an.avg_dur"), value: fmtDur(d.avg_duration_s),
        sub: d.latency && d.latency.p50 != null
          ? `p50 ${fmtDur(d.latency.p50)} · p95 ${fmtDur(d.latency.p95)}` : "" })}
      ${kpiCard({ label: t("stats.findings"), value: fmtNum(d.findings_total),
        delta: winDelta(fVals), spark: sparkline(fVals) })}
      ${tk ? kpiCard({ label: t("tk.total"), value: fmtCompact(tkTotal),
        delta: winDelta(tkDayVals), spark: sparkline(tkDayVals) }) : ""}
      ${tk && tk.cache_hit_rate != null ? kpiCard({ label: t("tk.cache_hit"),
        value: fmtPct(tk.cache_hit_rate),
        sub: `${fmtCompact(_num(tkTotals.cache_read_tokens))} / ${fmtCompact(_num(tkTotals.prompt_tokens))}` }) : ""}
      ${kpiCard({ label: t("stats.outdated"), value: odRate, sub: odSub })}
    </div></div>`;

  return kpis +
    panel(t("an.findings"), "", findingsBody) +
    perDay + (tk ? tokenUsagePanel(tk) : "") +
    `${perRepo}${perModel}${perAuthor}${resolution}${acceptance}${quality}${tail}`;
}

/* ---------- Stats: all-findings table + CSV export ---------- */
const PAGE_SIZE = 20;
const _stf = { q: "", sev: "all", cat: "all", rows: null, runs: null, page: 0 };  // rows/runs: null = loading/failed

function pageWin(total, page) {
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const p = Math.min(Math.max(0, page | 0), pages - 1);
  return { p, pages, start: p * PAGE_SIZE, end: Math.min(total, (p + 1) * PAGE_SIZE) };
}

function pagerHtml(total, page) {
  const w = pageWin(total, page);
  if (w.pages <= 1) return "";
  return `<div class="pager" role="navigation" aria-label="${esc(t("pg.aria"))}">
    <button class="btn btn-ghost btn-sm" data-pg="-1"${w.p === 0 ? " disabled" : ""}>${esc(t("pg.prev"))}</button>
    <span class="t-meta">${esc(t("pg.info", { from: w.start + 1, to: w.end, total }))}</span>
    <button class="btn btn-ghost btn-sm" data-pg="1"${w.p >= w.pages - 1 ? " disabled" : ""}>${esc(t("pg.next"))}</button>
  </div>`;
}

function bindPager(host, total, getPage, setPage, rerender) {
  if (!host) return;
  host.querySelectorAll("[data-pg]").forEach(b => b.onclick = () => {
    setPage(getPage() + (+b.dataset.pg));
    rerender();
  });
}

function statsFindingsPanel() {
  const sevBtn = (s) =>
    `<button class="btn btn-sm stf-sev${s === _stf.sev ? " on" : ""}" data-sev="${s}">${s === "all" ? esc(t("stats.sev_all")) : "P" + s[1].toUpperCase()}</button>`;
  return panel(t("stats.all_findings"), t("stats.all_findings.note"),
    `<div class="toolbar" style="margin-bottom:10px">
      <input id="stf-q" type="search" placeholder="${esc(t("stats.fnd_filter_ph"))}" value="${esc(_stf.q)}" aria-label="${esc(t("stats.fnd_filter_aria"))}">
      <span id="stf-sev" style="display:flex;gap:6px">${["all", "p0", "p1", "p2", "p3"].map(sevBtn).join("")}</span>
      <select id="stf-cat" class="btn btn-sm" aria-label="${esc(t("stats.cat_filter_aria"))}"><option value="all">${esc(t("stats.cat_all"))}</option></select>
      <button class="btn btn-ghost btn-sm" id="stf-csv"${_stf.rows && statsFindingsFiltered().length ? "" : " disabled"}>${t("stats.export_csv")}</button>
      <span class="t-meta" id="stf-meta"></span>
    </div>
    <div id="stf-verdicts" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px"></div>
    <div id="stf-body">${skel(5)}</div>`);
}

function flattenRunFindings(runs) {
  const rows = [];
  for (const r of runs || []) {
    if (!r || !Array.isArray(r.findings)) continue;
    const repo = String(r.repo || "");
    const pr = prNum(r.pr ?? r.pull_request ?? r.pr_number ?? r.api_url);
    const ts = runTs(r);
    const model = String(r.model || "");
    const outcome = runStatus(r) || String(r.outcome || "");
    for (const f of r.findings) {
      if (!f || typeof f !== "object") continue;
      rows.push({
        ts, repo, pr,
        severity: String(f.severity || "").toUpperCase(),
        category: String(f.category || "").toLowerCase(),
        file: String(f.file || ""),
        line: f.line ?? "",
        title: String(f.title || ""),
        model, outcome,
      });
    }
  }
  rows.sort((a, b) => b.ts - a.ts);
  return rows;
}

function statsFindingsFiltered() {
  const q = (_stf.q || "").toLowerCase();
  const sev = (_stf.sev || "all").toUpperCase();
  return (_stf.rows || []).filter(r => {
    if (sev !== "ALL" && r.severity !== sev) return false;
    if (_stf.cat !== "all" && r.category !== _stf.cat) return false;
    if (q && !(r.title + " " + r.file + " " + r.repo + " " + r.category).toLowerCase().includes(q)) return false;
    return true;
  });
}

function statsFindingRow(r) {
  const loc = r.file + (r.line !== "" && r.line != null ? ":" + r.line : "");
  const href = r.repo && r.pr ? rvHref(r.repo, r.pr) : "";
  return `<tr>
    <td class="nowrap faint mono" style="font-size:11px">${r.ts ? esc(fmtClock(r.ts)) : "—"}</td>
    <td class="mono nowrap" style="font-size:11.5px">${href
      ? `<a href="${href}" title="${esc(r.repo)}">${esc(r.repo)} <span class="faint">#${esc(r.pr)}</span></a>`
      : esc(r.repo || "—")}</td>
    <td>${sevBadge(r.severity)}</td>
    <td class="mono dim" style="font-size:11px;white-space:nowrap">${r.category ? esc(r.category) : '<span class="faint">—</span>'}</td>
    <td class="mono" style="font-size:11.5px;max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(loc)}">${esc(loc || "—")}</td>
    <td class="dim" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(r.title)}">${esc(r.title || "—")}</td>
    <td class="mono dim" style="font-size:11px">${esc(r.model || "—")}</td>
  </tr>`;
}

function renderStatsFindings() {
  const body = $("#stf-body"), meta = $("#stf-meta"), csv = $("#stf-csv");
  const vhost = $("#stf-verdicts");
  if (vhost) {
    const counts = {};
    if (_stf.runs) for (const it of latestVerdicts(_stf.runs, 100000)) {
      counts[it.v.key] = (counts[it.v.key] || 0) + 1;
    }
    const keys = ["approve", "approve_comments", "changes_suggested", "request_changes"];
    vhost.innerHTML = keys.filter(k => counts[k]).map(k =>
      `<span class="vchip${k === "request_changes" ? " req" : ""}">${esc(t("art.verdict." + k))} · ${counts[k]}</span>`).join("") +
      (keys.some(k => counts[k]) ? `<span class="faint" style="font-size:12px;align-self:center">${esc(t("stats.verdict_dist.note"))}</span>` : "");
  }
  if (!body) return;
  if (_stf.rows === null) {
    body.innerHTML = errBox(t("err.findings"));
    if (meta) meta.textContent = "";
    if (csv) csv.disabled = true;
    return;
  }
  const catSel = $("#stf-cat");
  if (catSel) {
    const cats = [...new Set((_stf.rows || []).map(r => r.category).filter(Boolean))].sort();
    const keep = _stf.cat;
    catSel.innerHTML = `<option value="all">${esc(t("stats.cat_all"))}</option>` +
      cats.map(c => `<option value="${esc(c)}"${c === keep ? " selected" : ""}>${esc(c)}</option>`).join("");
    if (!cats.includes(keep)) _stf.cat = "all";
  }
  const rows = statsFindingsFiltered();
  const w = pageWin(rows.length, _stf.page);
  _stf.page = w.p;
  if (csv) csv.disabled = !rows.length;
  if (meta) meta.textContent = t("rv.findings.count", { n: rows.length });
  if (!rows.length) {
    body.innerHTML = empty(_stf.rows.length ? t("empty.fnd_filter") : t("empty.all_findings"));
    return;
  }
  body.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.when")}</th><th>${t("th.repo")}</th><th>${t("th.sev")}</th>
      <th>${t("th.category")}</th><th>${t("th.file")}</th><th>${t("th.title")}</th><th>${t("th.model")}</th>
    </tr></thead><tbody>${rows.slice(w.start, w.end).map(statsFindingRow).join("")}</tbody></table>` +
    pagerHtml(rows.length, _stf.page);
  bindPager(body, rows.length, () => _stf.page, p => { _stf.page = p; }, renderStatsFindings);
}

function bindStatsFindings() {
  const q = $("#stf-q");
  if (q) q.oninput = () => { _stf.q = q.value; _stf.page = 0; renderStatsFindings(); };
  document.querySelectorAll("#stf-sev [data-sev]").forEach(b => b.onclick = () => {
    _stf.sev = b.dataset.sev; _stf.page = 0;
    document.querySelectorAll("#stf-sev [data-sev]").forEach(x => {
      x.classList.toggle("on", x === b);
    });
    renderStatsFindings();
  });
  const csv = $("#stf-csv");
  if (csv) csv.onclick = exportStatsFindingsCsv;
  const catSel = $("#stf-cat");
  if (catSel) catSel.onchange = () => { _stf.cat = catSel.value; _stf.page = 0; renderStatsFindings(); };
  loadStatsFindings();
}

async function loadStatsFindings() {
  const body = $("#stf-body"); if (!body) return;
  const runs = await fetchRuns("?limit=2000");
  _stf.runs = Array.isArray(runs) ? runs : null;
  _stf.rows = _stf.runs ? flattenRunFindings(_stf.runs) : null;
  renderStatsFindings();
}

const csvCell = (v) => {
  const s = String(v ?? "");
  return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
};

function exportStatsFindingsCsv() {
  const rows = statsFindingsFiltered();
  if (!rows.length) return;
  const head = ["When", "Repo", "PR", "Severity", "Category", "File", "Line", "Title", "Model", "Outcome"];
  const lines = [head.map(csvCell).join(",")];
  for (const r of rows) {
    lines.push([
      r.ts ? new Date(r.ts * 1000).toISOString() : "",
      r.repo, r.pr, r.severity, r.category, r.file, r.line, r.title, r.model, r.outcome,
    ].map(csvCell).join(","));
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" }));
  a.download = "findings.csv";
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

const _evPg = { runs: 0, cases: 0 };
let _evalData = null;
