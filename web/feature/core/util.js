/* feature/util.js — split from app.js */
"use strict";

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

const debounce = (fn, ms) => {
  let timer = null;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
};

async function api(path) {
  const r = await fetch(API + path, { headers: { Accept: "application/json" } });
  if (r.status === 401) {
    location.href = ROOT + "dashboard/login.html";
    throw new Error(path + " → HTTP 401");
  }
  if (!r.ok) throw new Error(path + " → HTTP " + r.status);
  const body = await r.json();
  // During a pollEvery tick, buffer bodies so the poller can detect
  // unchanged responses and back off (see i18n.js).
  if (typeof _apiTickBuf !== "undefined" && _apiTickBuf) _apiTickBuf.push(body);
  return body;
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
  return `<div class="err-box">${esc(msg)} <button type="button" class="e-action" data-err-retry>${esc(t("err.retry"))}</button></div>`;
}

/* breadcrumb trail: crumbs([[label, href], ...], currentLabel) */
function crumbs(items, current) {
  const parts = items.map(([label, href]) =>
    `<a href="${esc(href)}">${esc(label)}</a>`).join(`<span class="sep">/</span>`);
  return `<nav class="crumbs" aria-label="breadcrumb">${parts}` +
    (current ? `<span class="sep">/</span><span class="cur">${esc(current)}</span>` : "") +
    `</nav>`;
}

/* ---------- charts (hand-rolled SVG, monochrome) ---------- */
const CH_W = 640;
const _num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : null; };
const fmtCompact = (n) => {
  n = Number(n) || 0;
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
  return String(Math.round(n));
};
const fmtCost = (c) => c == null ? "—" :
  "$" + (Math.abs(c) < 0.01 ? Number(c).toFixed(4) : Number(c).toFixed(2));

function _niceMax(v) {
  if (!(v > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
}

/* last `win` points vs the `win` before them; null when either side is empty/zero */
function winDelta(values, win = 7) {
  const v = (values || []).map(x => _num(x) || 0);
  if (v.length < win * 2) return null;
  const recent = v.slice(-win).reduce((a, b) => a + b, 0);
  const prev = v.slice(-win * 2, -win).reduce((a, b) => a + b, 0);
  return prev > 0 ? (recent - prev) / prev : null;
}

const _chartPad = { t: 10, r: 10, b: 20, l: 40 };
function _chartY(max, ih) { return v => _chartPad.t + ih - (v / max) * ih; }
function _chartGrid(max, Y, fmt) {
  return [0, .25, .5, .75, 1].map(f => {
    const v = f * max, y = Y(v);
    return `<line class="ch-grid" x1="${_chartPad.l}" x2="${CH_W - _chartPad.r}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}"/>` +
      `<text class="ch-label" x="${_chartPad.l - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end">${esc(fmt(v))}</text>`;
  }).join("");
}
function _chartXLabels(labels, X, height) {
  const n = labels.length, every = Math.max(1, Math.ceil(n / 8));
  return labels.map((d, i) => (i % every === 0 || i === n - 1)
    ? `<text class="ch-label" x="${X(i).toFixed(1)}" y="${height - 5}" text-anchor="middle">${esc(String(d || "").slice(5))}</text>`
    : "").join("");
}
const _chartEmpty = () => `<div class="chart chart-empty faint">${esc(t("chart.empty"))}</div>`;

/* labels + series [{name?, values, cmp?}] -> area/line SVG. Nulls bridge gaps;
   cmp series render dashed without dots-on-hover clutter. */
function lineChart({ labels = [], series = [], height = 150, fmt = fmtCompact, aria = "" }) {
  const n = labels.length;
  const usable = series.map(s => ({ ...s, vals: (s.values || []).map(_num) }))
    .filter(s => s.vals.some(v => v != null));
  if (!n || !usable.length) return _chartEmpty();
  const pad = _chartPad, iw = CH_W - pad.l - pad.r, ih = height - pad.t - pad.b;
  let max = 0;
  for (const s of usable) for (const v of s.vals) if (v != null && v > max) max = v;
  max = _niceMax(max);
  const Y = _chartY(max, ih), baseY = pad.t + ih;
  const X = i => pad.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const paths = usable.map(s => {
    const known = s.vals.map((v, i) => v == null ? null : [X(i), Y(v)]).filter(Boolean);
    if (!known.length) return "";
    let d;
    if (known.length === 1) {
      const [x, y] = known[0];
      d = `M${x.toFixed(1)} ${y.toFixed(1)} L${(x + 8).toFixed(1)} ${y.toFixed(1)}`;
    } else {
      d = known.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" ");
    }
    const cls = s.cmp ? "ch-cmp" : "ch-main";
    let out = `<path class="${cls}" d="${d}"/>`;
    if (!s.cmp && known.length > 1)
      out += `<path class="ch-area" d="${d} L${known[known.length - 1][0].toFixed(1)} ${baseY} L${known[0][0].toFixed(1)} ${baseY} Z"/>`;
    if (n <= 90) s.vals.forEach((v, i) => {
      if (v == null) return;
      const lbl = `${labels[i] ?? i}: ${fmt(v)}` + (s.name ? ` — ${s.name}` : "");
      out += `<circle class="ch-dot${s.cmp ? " ch-dot-cmp" : ""}" cx="${X(i).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="2.5"><title>${esc(lbl)}</title></circle>`;
    });
    return out;
  }).join("");
  return `<div class="chart" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${CH_W} ${height}" aria-hidden="true">` +
    `${_chartGrid(max, Y, fmt)}<line class="ch-axis" x1="${pad.l}" x2="${CH_W - pad.r}" y1="${baseY}" y2="${baseY}"/>` +
    `${_chartXLabels(labels, X, height)}${paths}</svg></div>`;
}

/* items [{label, value, tip?}] -> vertical or horizontal bar SVG */
function barChart({ items = [], labels = null, values = null, height = 150,
                    fmt = fmtCompact, horizontal = false, aria = "" }) {
  const its = items.length ? items
    : (labels || []).map((label, i) => ({ label, value: _num(values && values[i]), tip: null }));
  const vals = its.map(it => _num(it.value));
  const n = its.length;
  if (!n || !vals.some(v => v != null && v > 0)) return _chartEmpty();
  const max = _niceMax(Math.max(...vals.map(v => v || 0))) || 1;
  const hot = vals.indexOf(Math.max(...vals.map(v => v || 0)));
  const tipOf = (it, v, i) => esc(it.tip || `${it.label ?? i}: ${fmt(v)}`);
  if (horizontal) {
    const labelW = 150, valW = 80;
    const rowH = Math.max(17, Math.min(30, height / n));
    const svgH = Math.ceil(rowH * n) + 4;
    const barX = labelW, barMax = CH_W - labelW - valW - 8;
    const rows = its.map((it, i) => {
      const v = vals[i] || 0, cy = 4 + i * rowH + rowH / 2;
      const lbl = String(it.label ?? "");
      const short = lbl.length > 26 ? lbl.slice(0, 25) + "…" : lbl;
      const w = Math.max(2, (v / max) * barMax);
      return `<text class="ch-hlabel" x="0" y="${(cy + 4).toFixed(1)}"><title>${esc(lbl)}</title>${esc(short)}</text>` +
        `<rect class="ch-bar${i === hot ? " hot" : ""}" x="${barX}" y="${(cy - 5).toFixed(1)}" width="${w.toFixed(1)}" height="10" rx="1"><title>${tipOf(it, v, i)}</title></rect>` +
        `<text class="ch-hval" x="${CH_W - 4}" y="${(cy + 4).toFixed(1)}" text-anchor="end">${esc(fmt(v))}</text>`;
    }).join("");
    return `<div class="chart" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${CH_W} ${svgH}" aria-hidden="true">${rows}</svg></div>`;
  }
  const pad = _chartPad, iw = CH_W - pad.l - pad.r, ih = height - pad.t - pad.b;
  const Y = _chartY(max, ih), baseY = pad.t + ih;
  const slot = iw / n, bw = Math.min(30, slot * 0.62);
  const X = i => pad.l + slot * i + slot / 2;
  const bars = its.map((it, i) => {
    const v = vals[i] || 0;
    const y = Y(v), h = Math.max(1, baseY - y);
    return `<rect class="ch-bar${i === hot ? " hot" : ""}" x="${(X(i) - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="1"><title>${tipOf(it, v, i)}</title></rect>`;
  }).join("");
  return `<div class="chart" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${CH_W} ${height}" aria-hidden="true">` +
    `${_chartGrid(max, Y, fmt)}<line class="ch-axis" x1="${pad.l}" x2="${CH_W - pad.r}" y1="${baseY}" y2="${baseY}"/>` +
    `${_chartXLabels((labels || its.map(it => it.label)), X, height)}${bars}</svg></div>`;
}

/* segments [{label, value, cls?}] -> SVG donut; cls defaults rotate ch-d0..3 */
function donutChart(segments, opts = {}) {
  const size = opts.size || 128, th = opts.thickness || 13;
  const segs = (segments || []).filter(s => (Number(s.value) || 0) > 0);
  const total = segs.reduce((a, s) => a + Number(s.value), 0);
  if (!segs.length || !(total > 0)) return _chartEmpty();
  const r = (size - th) / 2, c = 2 * Math.PI * r, cx = size / 2;
  let acc = 0;
  const circles = segs.map((s, i) => {
    const len = (Number(s.value) / total) * c;
    const before = acc; acc += len;
    const after = c - acc;
    return `<circle class="ch-seg ${s.cls || "ch-d" + (i % 4)}" cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke-width="${th}" ` +
      `stroke-dasharray="0 ${before.toFixed(2)} ${len.toFixed(2)} ${Math.max(0, after).toFixed(2)}">` +
      `<title>${esc(s.label)}: ${esc(opts.fmt ? opts.fmt(s.value) : fmtNum(s.value))}</title></circle>`;
  }).join("");
  const center = opts.center != null
    ? `<text class="ch-donut-num" x="${cx}" y="${cx + 5}" text-anchor="middle">${esc(opts.center)}</text>` : "";
  return `<svg class="ch-donut" viewBox="0 0 ${size} ${size}" role="img" aria-label="${esc(opts.aria || "")}">` +
    `<g transform="rotate(-90 ${cx} ${cx})">${circles}</g>${center}</svg>`;
}

/* tiny area sparkline for KPI cards */
function sparkline(values, w = 150, h = 30) {
  const vals = (values || []).map(_num).filter(v => v != null);
  if (!vals.length) return "";
  const max = _niceMax(Math.max(...vals, 0));
  const n = vals.length;
  const X = i => n === 1 ? w / 2 : (i / (n - 1)) * w;
  const Y = v => h - 2 - (v / max) * (h - 6);
  const line = vals.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join(" ");
  const area = `${line} L${X(n - 1).toFixed(1)} ${h} L${X(0).toFixed(1)} ${h} Z`;
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" class="ch-spark" aria-hidden="true">` +
    `<path class="ch-area" d="${area}"/><path class="ch-main" d="${line}"/></svg>`;
}

/* KPI card: label, big value, optional ▲/▼ delta vs previous window, sub, sparkline */
function kpiCard({ label, value, delta = null, sub = "", spark = "", tip = "" }) {
  const dHtml = delta == null ? ""
    : `<span class="kpi-d ${delta > 0 ? "up" : delta < 0 ? "down" : "flat"}" title="${esc(t("tk.delta_tip"))}">${delta > 0 ? "▲" : delta < 0 ? "▼" : "•"} ${(Math.abs(delta) * 100).toFixed(1)}%</span>`;
  return `<div class="kpi"${tip ? ` title="${esc(tip)}"` : ""}>
    <span class="kpi-label">${label}</span>
    <span class="kpi-val">${value}</span>
    <span class="kpi-meta">${dHtml}${sub ? `<span class="kpi-sub">${sub}</span>` : ""}</span>
    ${spark ? `<div class="kpi-spark">${spark}</div>` : ""}
  </div>`;
}

/* ---------- token usage (analytics.tokens) ---------- */
function hasTokenData(d) {
  const tk = d && d.tokens;
  return !!(tk && tk.totals && (tk.runs | 0) > 0);
}
function _tokDayVal(r) {
  const tt = _num(r && r.total_tokens);
  return tt != null ? tt : (_num(r && r.prompt_tokens) || 0) + (_num(r && r.completion_tokens) || 0);
}

/* Shared token-usage body: mini stat strip + per-day area + mix donut + per-model bars */
function tokenUsagePanel(tokens) {
  const totals = (tokens && tokens.totals) || {};
  const g = k => _num(totals[k]) || 0;
  const prompt = g("prompt_tokens"), completion = g("completion_tokens");
  const cacheRead = g("cache_read_tokens"), cacheWrite = g("cache_creation_tokens");
  const total = g("total_tokens") || prompt + completion;
  const cost = _num(totals.cost_usd);
  const tkStat = (label, val, sub = "") =>
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num" style="font-size:20px">${val}</span><span class="s-sub">${sub}</span></div>`;
  const perPr = tokens.per_pr || null;
  const mini = `<div class="stats" style="border-bottom:1px solid var(--line)">
    ${tkStat(t("tk.prompt"), fmtCompact(prompt))}
    ${tkStat(t("tk.completion"), fmtCompact(completion))}
    ${tkStat(t("tk.cache_read"), fmtCompact(cacheRead))}
    ${tkStat(t("tk.cache_write"), fmtCompact(cacheWrite))}
    ${cost != null ? tkStat(t("tk.cost"), fmtCost(cost)) : ""}
    ${tokens.cache_hit_rate != null ? tkStat(t("tk.cache_hit"), fmtPct(tokens.cache_hit_rate)) : ""}
    ${tkStat(t("tk.total"), fmtCompact(total))}
    ${perPr && perPr.prs ? tkStat(t("tk.per_pr"),
      perPr.tokens_per_pr != null ? fmtCompact(perPr.tokens_per_pr) : "—",
      `${fmtNum(perPr.prs)} PR${perPr.prs === 1 ? "" : "s"}`) : ""}
    ${perPr && perPr.cost_per_pr != null ? tkStat(t("tk.cost_per_pr"), fmtCost(perPr.cost_per_pr)) : ""}
  </div>`;

  const pd = Array.isArray(tokens.per_day) ? tokens.per_day : [];
  const dayLabels = pd.map(r => r.date);
  const dayVals = pd.map(_tokDayVal);
  const dayChart = dayLabels.length
    ? lineChart({ labels: dayLabels, series: [{ values: dayVals }], height: 140, fmt: fmtCompact, aria: t("tk.per_day") })
    : `<span class="faint">—</span>`;

  const promptOther = Math.max(0, prompt - cacheRead - cacheWrite);
  const mixSegs = [
    { label: t("tk.cache_read"), value: cacheRead },
    { label: t("tk.prompt_other"), value: promptOther },
    { label: t("tk.completion"), value: completion },
    { label: t("tk.cache_write"), value: cacheWrite },
  ].filter(s => s.value > 0).sort((a, b) => b.value - a.value)
    .map((s, i) => ({ ...s, cls: "ch-d" + (i % 4) }));
  const mixDonut = donutChart(mixSegs, { size: 120, center: fmtCompact(total), fmt: fmtCompact, aria: t("tk.mix") });
  const mixLeg = `<div class="tk-leg-list">${mixSegs.map(s =>
    `<div class="tk-leg"><i class="tk-chip ${s.cls}"></i>${esc(s.label)} <b class="mono">${fmtCompact(s.value)}</b></div>`).join("")}</div>`;

  const modelItems = (Array.isArray(tokens.per_model) ? tokens.per_model : [])
    .map(m => ({
      label: m.model,
      value: _tokDayVal(m),
      tip: `${m.model}: ${fmtNum(_tokDayVal(m))} · ${t("tk.runs", { n: m.runs ?? 0 })}`,
    }))
    .filter(m => m.value > 0)
    .sort((a, b) => b.value - a.value)
    .slice(0, 12);
  const modelChart = modelItems.length
    ? barChart({ items: modelItems, horizontal: true,
        height: Math.min(340, Math.max(120, modelItems.length * 30)),
        fmt: fmtCompact, aria: t("tk.per_model") })
    : `<span class="faint">—</span>`;

  const stageItems = (Array.isArray(tokens.per_stage) ? tokens.per_stage : [])
    .map(s => ({
      label: s.stage,
      value: _tokDayVal(s),
      tip: `${s.stage}: ${fmtNum(_tokDayVal(s))} · ${s.calls ?? 0} calls`,
    }))
    .filter(s => s.value > 0)
    .sort((a, b) => b.value - a.value)
    .slice(0, 12);
  const stageChart = stageItems.length
    ? barChart({ items: stageItems, horizontal: true,
        height: Math.min(280, Math.max(100, stageItems.length * 30)),
        fmt: fmtCompact, aria: t("tk.per_stage") })
    : "";

  const body = mini +
    `<div class="an-grid">
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.per_day"))}</div>
        ${dayChart}
      </div>
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.mix"))}</div>
        <div style="display:flex;gap:18px;align-items:center">${mixDonut}${mixLeg}</div>
      </div>
    </div>` +
    `<div style="padding:10px 0">
      <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.per_model"))}</div>
      ${modelChart}
    </div>` +
    (stageChart ? `<div style="padding:10px 0">
      <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.per_stage"))}</div>
      ${stageChart}
    </div>` : "");
  return panel(t("tk.title"), t("tk.note", { n: tokens.runs ?? 0 }), body);
}
