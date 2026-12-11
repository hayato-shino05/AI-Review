/* feature/stats.js — split from app.js */
"use strict";

/* ---------- Stats ---------- */
const ST_TABS = ["overview", "findings"];

function statsTabsHtml() {
  return `<div class="st-tabs" role="tablist" aria-label="${esc(t("page.stats"))}">` +
    ST_TABS.map((k, i) =>
      `<button type="button" role="tab" class="st-tab${i ? "" : " on"}" data-st-tab="${k}" aria-selected="${i ? "false" : "true"}">${esc(t("stats.tab." + k))}</button>`).join("") +
    `</div>`;
}

/* small "Beta" pill worn by pages still being validated (eval, benchmark) */
function betaChip() {
  return `<span class="beta-chip">Beta</span>`;
}

function bindStatsTabs() {
  const host = document.querySelector(".st-tabs"); if (!host) return;
  const smooth = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  host.querySelectorAll("[data-st-tab]").forEach(b => b.onclick = () => {
    host.querySelectorAll("[data-st-tab]").forEach(x => {
      const on = x === b;
      x.classList.toggle("on", on);
      x.setAttribute("aria-selected", on ? "true" : "false");
    });
    const target = b.dataset.stTab === "findings" ? document.getElementById("stf-body") : null;
    if (target) target.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
    else window.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" });
  });
}

async function renderStatsView() {
  _stFull = null; _stSig = "";   // fresh mount — force the render branch
  view.innerHTML = head(t("page.stats"), t("page.stats.note")) +
    statsTabsHtml() +
    `<div id="st-body">${skel(6)}</div>`;
  bindStatsTabs();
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
      const meta = [l.author, l.path].filter(Boolean).join(",");
      const when = l.ts ? String(l.ts).slice(0, 16).replace("T", " ") : "";
      return `<div class="mem-item">
        <div class="mem-head">
          ${tag ? `<span class="mem-tag">${esc(tag)}</span>` : ""}
          <span class="faint mono mem-ts">${esc([when, meta].filter(Boolean).join(","))}</span>
        </div>
        <div class="mem-text">${esc(l.reply_text || l.summary || "")}</div>
      </div>`;
    }).join("");
    return `<details class="mem-repo"><summary>
        <span class="mono t-sm">${esc(r.repo)}</span>
        <span class="faint t-sm">${esc(t("stats.memory.count", { n: r.count ?? (r.learnings || []).length }))}</span>
      </summary><div class="mem-list">${items}</div></details>`;
  }).join("") : `<div class="faint mem-empty">${esc(t("stats.memory.empty"))}</div>`;
  const fb = Array.isArray(d.feedback_tail) ? d.feedback_tail : [];
  const fbBody = fb.length ? `<div class="mem-feedback">
      <div class="faint t-sm mb-xs">${esc(t("stats.memory.fb"))}</div>
      ${fb.map(f => `<div class="mem-item">
        <div class="mem-head">
          ${f.verdict ? `<span class="mem-tag">${esc(f.verdict)}</span>` : ""}
          <span class="faint mono mem-ts">${esc([f.repo, f.pr_url].filter(Boolean).join(","))}</span>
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

/* Cubic summary card: muted label + help icon, hero numeral, ↑/↓ delta in a
   good/bad colour with the comparison window named. `inverse` flips the sign
   meaning for metrics where less is better (findings, tokens). */
function stKpi({ label, value, delta = null, sub = "", tip = "", inverse = false }) {
  let meta = sub;
  if (delta != null) {
    const up = delta > 0, good = inverse ? !up : up;
    meta = `<span class="kpi-d ${up ? "up" : delta < 0 ? "down" : "flat"}${delta !== 0 && !good ? " bad" : ""}">${up ? "↑" : delta < 0 ? "↓" : "•"} ${(Math.abs(delta) * 100).toFixed(0)}%</span>` +
      `<span class="kpi-sub">${esc(t("tk.delta_tip"))}</span>`;
  }
  return `<div class="kpi">
    <span class="kpi-label">${label}${tip ? `<span class="kpi-help" role="img" aria-label="${esc(tip)}" title="${esc(tip)}">?</span>` : ""}</span>
    <span class="kpi-val">${value}</span>
    ${meta ? `<span class="kpi-meta">${meta}</span>` : ""}
  </div>`;
}

function statsSparkline(trend) {
  if (!trend.length) return "";
  const labels = trend.map(x => x.date);
  const total = trend.reduce((n, x) => n + (Number(x.count) || 0), 0);
  return `<div class="chart-leg"><span class="tk-leg"><i class="tk-chip ch-d0"></i>${esc(t("stats.findings"))} <b class="mono">${fmtNum(total)}</b></span></div>
    <div class="chart-wrap">${lineChart({
    labels, series: [{ values: trend.map(x => _num(x.count)) }],
    height: 190, fmt: fmtNum, aria: t("tip.stats_trend") })}</div>`;
}

/* Severity distribution — Cubic draws white bars; the legend keeps the --sev-pN ramp. */
// lookup keys kept in constants: i18n parity test only enforces literal t("...") calls
const ST_SEV_DESC = { p0: "stats.sev_desc.p0", p1: "stats.sev_desc.p1", p2: "stats.sev_desc.p2", p3: "stats.sev_desc.p3" };
const ST_SEV_NOTE = "stats.sev_note";
function statsSevBars(sev) {
  const keys = ST_SEV_KEYS.filter(k => Number(sev[k]) > 0);   // zero bands stay hidden (v1 rule)
  if (!keys.length) return `<div class="chart-empty faint">${esc(t("an.findings_none"))}</div>`;
  const W = 380, H = 220, pad = { t: 24, r: 8, b: 44, l: 36 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const max = _niceMax(Math.max(...keys.map(k => Number(sev[k]) || 0)));
  const Y = v => pad.t + ih - (v / max) * ih;
  const slot = iw / keys.length, bw = Math.min(70, slot * 0.5);
  const grid = [0, .25, .5, .75, 1].map(f => {
    const y = Y(f * max).toFixed(1);
    return `<line class="ch-grid" x1="${pad.l}" x2="${W - pad.r}" y1="${y}" y2="${y}"/>` +
      `<text class="ch-label" x="${pad.l - 6}" y="${(+y + 3).toFixed(1)}" text-anchor="end">${esc(fmtCompact(f * max))}</text>`;
  }).join("");
  const bars = keys.map((k, i) => {
    const v = Number(sev[k]) || 0, x = pad.l + slot * i + slot / 2, y = Y(v);
    const code = "P" + k[1].toUpperCase();
    return `<rect class="ch-bar ch-sev-${k}" x="${(x - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, pad.t + ih - y).toFixed(1)}" rx="2"><title>${code}: ${fmtNum(v)}</title></rect>` +
      `<text class="ch-hval" x="${x.toFixed(1)}" y="${(y - 8).toFixed(1)}" text-anchor="middle">${fmtNum(v)}</text>` +
      `<text class="ch-label" x="${x.toFixed(1)}" y="${H - 22}" text-anchor="middle">${code}</text>` +
      `<text class="ch-sub" x="${x.toFixed(1)}" y="${H - 6}" text-anchor="middle">${esc(t(ST_SEV_DESC[k]))}</text>`;
  }).join("");
  const aria = `${t("an.findings")}: ${keys.map(k => "P" + k[1].toUpperCase() + " " + fmtNum(sev[k])).join(", ")}`;
  return `<div class="chart sev-bars" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${W} ${H}" aria-hidden="true">` +
    `${grid}<line class="ch-axis" x1="${pad.l}" x2="${W - pad.r}" y1="${pad.t + ih}" y2="${pad.t + ih}"/>${bars}</svg></div>`;
}
function statsSevLegend(sev) {
  const keys = ST_SEV_KEYS.filter(k => Number(sev[k]) > 0);
  return keys.length
    ? `<div class="chart-leg">${keys.map(k =>
        `<span class="sev-leg"><i class="ch-sev-${k}"></i>P${k[1].toUpperCase()} <b class="mono">${fmtNum(sev[k])}</b></span>`).join("")}</div>`
    : "";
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
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num md">${val}</span><span class="s-sub">${sub || ""}</span></div>`;
  const sev = d.findings_by_severity || {};

  // findings per day + severity distribution — Cubic puts these side by side
  const trend = Array.isArray(d.findings_trend) ? d.findings_trend : [];
  const byFile = Array.isArray(d.findings_by_file) ? d.findings_by_file : [];
  const historyPanel = `<section class="an-panel">
      <span class="an-panel-title">${esc(t("stats.trend"))}</span>
      <span class="an-panel-note">${esc(t("tip.stats_trend"))}</span>
      ${trend.length ? statsSparkline(trend) : `<div class="chart-empty faint">${esc(t("chart.empty"))}</div>`}
    </section>`;
  const sevPanel = `<section class="an-panel">
      <span class="an-panel-title">${esc(t("an.findings"))}</span>
      <span class="an-panel-note">${esc(t(ST_SEV_NOTE))}</span>
      ${statsSevLegend(sev)}
      ${statsSevBars(sev)}
    </section>`;
  const overviewPanels = `<div class="an-cols">${historyPanel}${sevPanel}</div>`;

  // per-file breakdown keeps its own table below the two panels
  const byFilePanel = byFile.length
    ? panel(t("stats.by_file"), t("stats.by_file.note"),
      `<table class="tbl"><thead><tr>
          <th>${t("th.file")}</th><th>${t("stats.count")}</th>
          <th title="${esc(t("tip.stats_by_file"))}">${t("th.sev")}</th>
        </tr></thead><tbody>${byFile.map(f => `<tr>
          <td class="mono t-xs" title="${esc(f.file)}">${esc(f.file)}</td>
          <td class="num">${fmtNum(f.count)}</td>
          <td>${sevBadge(f.worst_severity)}</td>
        </tr>`).join("")}</tbody></table>`)
    : "";

  // reviews per day — area chart primary, paginated table in a collapsible
  const days = Array.isArray(d.reviews_per_day) ? d.reviews_per_day : [];
  const dayLabels = days.map(x => x.date);
  const dayVals = days.map(x => _num(x.count));
  const perDay = panel(t("an.per_day"), "",
    `<div class="chart-wrap">${lineChart({
      labels: dayLabels, series: [{ values: dayVals }],
      height: 160, fmt: fmtNum, aria: t("an.per_day") })}</div>` +
    (days.length ? `<details class="chart-data"><summary>${esc(t("chart.show_table"))}</summary>` +
      `<div class="pt-sm">${regStatTbl("day",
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
        <td class="mono nowrap t-xs" title="${esc(r.repo)}">${esc(r.repo)}</td>
        <td class="num">${fmtNum(r.reviews)}</td>
        <td class="num">${fmtPct(r.success_rate)}</td>
        <td class="num dim nowrap">${fmtDur(r.avg_duration_s)}</td>
        <td class="num">${fmtNum(r.findings_total)}</td>
        <td class="num dim">${fmtNum(r.p0)}</td>
        <td class="num dim">${fmtNum(r.p1)}</td>
        <td class="num dim">${fmtNum(r.p2)}</td>
        <td class="num dim">${fmtNum(r.p3)}</td>
        <td class="faint nowrap t-xs">${statCell(fmtLastSeen(r.last_seen))}</td>
      </tr>`;
  const perRepo = panel(t("stats.per_repo"), "",
    repos.length ? regStatTbl("repo", repoHead, w => repos.slice(w.start, w.end).map(repoRow).join(""), repos.length)
    : `<div class="chart-empty faint">${esc(t("chart.empty"))}</div>`);

  // per model — new per_model rows, fallback to model_usage counts
  const models = Array.isArray(d.per_model) && d.per_model.length ? d.per_model
    : Object.entries(d.model_usage || {}).map(([model, calls]) => ({ model, calls }));
  const modelRow = m => `<tr>
        <td class="mono t-xs" title="${esc(m.model)}">${esc(m.model)}</td>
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
    : `<div class="chart-empty faint">${esc(t("chart.empty"))}</div>`);

  // per author — absent on old backends / runs without author metadata
  const authors = Array.isArray(d.per_author) ? d.per_author : [];
  const authorRow = a => {
    const rate = a && a.reviews ? (Number(a.successes) || 0) / Number(a.reviews) : null;
    return `<tr>
          <td class="mono t-xs">${esc((a && a.author) || "—")}</td>
          <td class="num">${fmtNum(a && a.reviews)}</td>
          <td class="num">${fmtPct(rate)}</td>
          <td class="num">${fmtNum(a && a.findings_total)}</td>
          <td class="num dim">${fmtNum(a && a.p0)}</td>
          <td class="num dim">${fmtNum(a && a.p1)}</td>
          <td class="num dim">${fmtNum(a && a.p2)}</td>
          <td class="num dim">${fmtNum(a && a.p3)}</td>
          <td class="faint nowrap t-xs">${statCell(fmtLastSeen(a && a.last_seen))}</td>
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
    : `<div class="faint mem-empty">${esc(t("stats.author_none"))}</div>`);

  // resolution — merged/closed PRs joined to their last review (absent on old backends)
  const res = (d && d.resolution) || null;
  const resolution = res ? panel(t("stats.resolution"), t("tip.stats_resolution"),
    `<div class="stats plain">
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
      `<div class="stats plain">
        ${stat(t("stats.acc_rate"), accTot ? fmtPct(accRes / accTot) : "—",
          `${fmtNum(accRes)}/${fmtNum(accTot)}`)}
        ${stat(t("stats.acc_latest"), accTrend.length && accTrend[accTrend.length - 1].rate != null
          ? fmtPct(accTrend[accTrend.length - 1].rate) : "—")}
        ${rx && rx.records ? stat(t("stats.reactions"),
          `+${fmtNum(rx.positive)} / −${fmtNum(rx.negative)}`,
          `${fmtNum(rx.records)} ${t("stats.reaction_records")}`) : ""}
      </div>` +
      (accTrend.length
        ? `<div class="chart-wrap">${lineChart({
            labels: accTrend.map(x => x.date),
            series: [{ values: accTrend.map(x => _num(x.rate)) }],
            height: 120, fmt: fmtPct, aria: t("stats.acceptance") })}</div>` : "") +
      (cats.length
        ? `<div class="chip-row pad">${cats.map(c =>
            `<span class="vchip">${esc(c.category)},${fmtNum(c.count)}</span>`).join("")}</div>` : ""))
    : "";

  // quality gate + A-E ratings (SonarQube parity): only rendered once run
  // records carry gate_status/ratings — absent on older backends.
  const q = (d && d.quality) || null;
  const ratingDist = q && q.ratings ? Object.entries(q.ratings).map(([qual, dist]) => {
    const letters = Object.entries(dist || {}).map(([L, n]) => `${L} ${fmtNum(n)}`).join(" ");
    return letters ? `<span class="vchip" title="${esc(qual)}">${esc(qual.slice(0, 3))} ${esc(letters)}</span>` : "";
  }).join("") : "";
  const quality = q
    ? panel(t("stats.quality"), t("tip.stats_quality"),
      `<div class="stats plain">
        ${stat(t("stats.gate_pass"), q.pass_rate != null ? fmtPct(q.pass_rate) : "—",
          `${fmtNum(q.passed)}/${fmtNum(q.evaluated)}`)}
        ${stat(t("stats.gate_failed"), fmtNum(q.failed))}
        ${q.skipped ? stat(t("stats.gate_skipped"), fmtNum(q.skipped)) : ""}
      </div>` +
      (ratingDist ? `<div class="chip-row pad">${ratingDist}</div>` : ""))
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
      { label: "th.error", html: r => `<span class="dim hclip clip-420" title="${esc(r.error)}">${esc(r.error)}</span>` },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]);

  // KPI cards — deltas compare last 7 days vs the 7 before (14-day window).
  // Cubic layout: three headline cards on top, compact strip for the rest.
  const tk = hasTokenData(d) ? d.tokens : null;
  const tkTotals = tk ? (tk.totals || {}) : {};
  const tkTotal = tk
    ? (_num(tkTotals.total_tokens) || (_num(tkTotals.prompt_tokens) || 0) + (_num(tkTotals.completion_tokens) || 0))
    : 0;
  const tkDayVals = tk
    ? (Array.isArray(tk.per_day) ? tk.per_day : []).map(_tokDayVal)
    : [];
  const fVals = trend.map(x => _num(x.count));
  const heroKpis = `<div class="kpi-grid st-kpi-hero">
      ${stKpi({ label: t("an.reviews"), value: fmtNum(d.reviews_total),
        delta: winDelta(dayVals), tip: t("an.reviews.note") })}
      ${stKpi({ label: t("an.success"), value: fmtPct(d.success_rate),
        sub: `${fmtNum(d.failures)} ${t("stats.failed")}`, tip: t("an.success.note") })}
      ${stKpi({ label: t("an.avg_dur"), value: fmtDur(d.avg_duration_s),
        sub: d.latency && d.latency.p50 != null
          ? `p50 ${fmtDur(d.latency.p50)},p95 ${fmtDur(d.latency.p95)}` : "",
        tip: t("an.avg_dur.note") })}
    </div>`;
  const moreKpis = `<div class="kpi-grid st-kpi-more">
      ${stKpi({ label: t("stats.findings"), value: fmtNum(d.findings_total),
        delta: winDelta(fVals), inverse: true })}
      ${tk ? stKpi({ label: t("tk.total"), value: fmtCompact(tkTotal),
        delta: winDelta(tkDayVals), inverse: true }) : ""}
      ${tk && tk.cache_hit_rate != null ? stKpi({ label: t("tk.cache_hit"),
        value: fmtPct(tk.cache_hit_rate),
        sub: `${fmtCompact(_num(tkTotals.cache_read_tokens))} / ${fmtCompact(_num(tkTotals.prompt_tokens))}` }) : ""}
      ${stKpi({ label: t("stats.outdated"), value: odRate, sub: odSub })}
    </div>`;
  const kpis = `<div class="kpi-panel">${heroKpis}${moreKpis}</div>`;

  return kpis + overviewPanels + byFilePanel +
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
    `<div class="toolbar mb-sm">
      <input id="stf-q" type="search" placeholder="${esc(t("stats.fnd_filter_ph"))}" value="${esc(_stf.q)}" aria-label="${esc(t("stats.fnd_filter_aria"))}">
      <span id="stf-sev" class="chip-row tight">${["all", "p0", "p1", "p2", "p3"].map(sevBtn).join("")}</span>
      <select id="stf-cat" class="btn btn-sm" aria-label="${esc(t("stats.cat_filter_aria"))}"><option value="all">${esc(t("stats.cat_all"))}</option></select>
      <button class="btn btn-ghost btn-sm" id="stf-csv"${_stf.rows && statsFindingsFiltered().length ? "" : " disabled"}>${t("stats.export_csv")}</button>
      <span class="t-meta" id="stf-meta"></span>
    </div>
    <div id="stf-verdicts" class="chip-row mb-sm"></div>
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
    <td class="nowrap faint mono t-xs">${r.ts ? esc(fmtClock(r.ts)) : "—"}</td>
    <td class="mono nowrap t-xs">${href
      ? `<a href="${href}" title="${esc(r.repo)}">${esc(r.repo)} <span class="faint">#${esc(r.pr)}</span></a>`
      : esc(r.repo || "—")}</td>
    <td>${sevBadge(r.severity)}</td>
    <td class="mono dim nowrap t-xs">${r.category ? esc(r.category) : '<span class="faint">—</span>'}</td>
    <td class="mono t-xs hclip clip-280" title="${esc(loc)}">${esc(loc || "—")}</td>
    <td class="dim hclip clip-340" title="${esc(r.title)}">${esc(r.title || "—")}</td>
    <td class="mono dim t-xs">${esc(r.model || "—")}</td>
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
      `<span class="vchip${k === "request_changes" ? " req" : ""}">${esc(t("art.verdict." + k))},${counts[k]}</span>`).join("") +
      (keys.some(k => counts[k]) ? `<span class="faint t-sm">${esc(t("stats.verdict_dist.note"))}</span>` : "");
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
