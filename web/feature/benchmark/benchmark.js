/* feature/benchmark.js — split from app.js */
"use strict";

/* ---------- Benchmark ---------- */
function benchResearchPanel(b) {
  const files = (b && b.files) || [];
  return panel(t("bm.research"), t("bm.research.note"),
    files.length ? `<table class="tbl"><thead><tr><th>${t("th.file")}</th><th>${t("th.title")}</th><th>${t("th.size")}</th></tr></thead><tbody>${files.map(f => `<tr>
      <td class="mono nowrap" style="font-size:11.5px">${esc(f.file)}</td>
      <td class="dim">${esc(f.title || "—")}</td>
      <td class="num dim nowrap">${fmtBytes(f.size)}</td>
    </tr>`).join("")}</tbody></table>` : empty(t("empty.bench_files")));
}

async function renderBenchmark() {
  view.innerHTML = head(t("page.benchmark"), t("page.benchmark.note")) +
    `<div class="panel"><div class="stats" id="bm-stats">${skel(5)}</div></div>` +
    `<div id="bm-trends">${skel(3)}</div>` +
    `<div id="bm-ab">${skel(3)}</div>` +
    `<div id="bm-compare">${skel(5)}</div>` +
    `<div id="bm-research">${skel(3)}</div>`;
  const [d, b] = await Promise.all([
    api("/eval").catch(() => null),
    api("/benchmarks").catch(() => null),
  ]);
  if (d === null && b === null) {
    setConn("err");
    $("#bm-stats").className = "";
    $("#bm-stats").innerHTML = errBox(t("err.benchmark"));
    $("#bm-trends").innerHTML = "";
    $("#bm-ab").innerHTML = "";
    $("#bm-compare").innerHTML = "";
    $("#bm-research").innerHTML = "";
    return;
  }
  setConn("ok");
  if (d === null) {
    // /eval down but research notes still render — don't fake an empty ledger.
    $("#bm-stats").className = "";
    $("#bm-stats").innerHTML = errBox(t("err.benchmark"));
    $("#bm-trends").innerHTML = "";
    $("#bm-ab").innerHTML = "";
    $("#bm-compare").innerHTML = "";
    $("#bm-research").innerHTML = benchResearchPanel(b);
    return;
  }
  renderBenchmarkData(d, b);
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
  const hasTok = runs.some(r => _runTok(r) > 0);
  const tokTotal = runs.reduce((a, r) => a + _runTok(r), 0);
  const tokStats = hasTok ? [
    stat(t("th.tokens"), fmtCompact(tokTotal),
         t("ev.ledger.note", { n: runs.length })),
    stat(t("tk.per_run"), fmtCompact(runs.length ? tokTotal / runs.length : 0),
         latest && _runTok(latest) ? fmtCompact(_runTok(latest)) + " " + t("bm.latest").toLowerCase() : ""),
  ] : [];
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
    ...tokStats,
  ].join("") : empty(t("empty.benchmark"),
    `<div class="e-hint">${esc(t("empty.benchmark.hint"))}</div>`);

  // trend charts — recall & judge across all recorded runs
  const trendLbls = runs.map(r => (r.run_at || "").slice(0, 16));
  $("#bm-trends").innerHTML = runs.length ? panel(t("bm.trends"), t("bm.trends.note"),
    `<div class="an-grid">
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("th.recall"))}</div>
        ${lineChart({ labels: trendLbls, height: 140, fmt: fmtPct, aria: t("th.recall"),
          series: [{ values: runs.map(r => r.recall_rate) }] })}
      </div>
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("th.judge"))}</div>
        ${lineChart({ labels: trendLbls, height: 140, fmt: v => (v ?? 0).toFixed(1), aria: t("th.judge"),
          series: [{ values: runs.map(r => r.judge_score) }] })}
      </div>
    </div>`) : "";

  // A/B run picker — arbitrary pair comparison
  const abHost = $("#bm-ab");
  if (abHost) {
    abHost.innerHTML = runComparePanelHtml(runs, "bench");
    bindRunCompare(abHost, runs, "bench");
  }

  // comparison table — newest first, delta vs the run before it
  const rows = [...runs].reverse().slice(0, 30);
  const recalls = runs.map(r => r.recall_rate).filter(v => v != null);
  const bestRecall = recalls.length ? Math.max(...recalls) : null;
  $("#bm-compare").innerHTML = panel(t("bm.comparison"), t("bm.comparison.note"),
    rows.length ? `<table class="tbl"><thead><tr>
      <th>${t("th.run_at")}</th><th>${t("th.mode")}</th><th>${t("th.cases")}</th>
      <th>${t("th.recall")}</th><th>Δ</th><th>${t("th.judge")}</th><th>Δ</th>
      <th>${t("th.p1")}</th><th>${t("th.fp")}</th><th>${t("th.duration")}</th>
      ${hasTok ? `<th>${esc(t("th.tokens"))}</th>` : ""}
    </tr></thead><tbody>${rows.map((r, i) => {
      const idx = runs.indexOf(r);
      const older = idx > 0 ? runs[idx - 1] : null;
      const isBest = bestRecall != null && r.recall_rate === bestRecall;
      return `<tr${isBest ? ` title="${esc(t("bm.best"))}"` : ""}>
        <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}${isBest ? ` <span class="st st-run" title="${esc(t("tip.best"))}">★</span>` : ""}</td>
        <td class="dim">${esc(r.mode || "—")}</td>
        <td class="num">${fmtNum(r.total_cases)}</td>
        <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
        <td class="num" title="${esc(t("tip.delta_col"))}">${older ? delta(r.recall_rate, older.recall_rate) : '<span class="faint">—</span>'}</td>
        <td class="num">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
        <td class="num" title="${esc(t("tip.delta_col"))}">${older ? delta(r.judge_score, older.judge_score) : '<span class="faint">—</span>'}</td>
        <td class="num">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
        <td class="num">${fmtNum(r.false_positives)}</td>
        <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
        ${hasTok ? `<td class="num dim nowrap">${_runTok(r) ? fmtCompact(_runTok(r)) : "—"}</td>` : ""}
      </tr>`;
    }).join("")}</tbody></table>` : empty(t("empty.benchmark"),
      `<div class="e-hint">${esc(t("empty.benchmark.hint"))}</div>`));

  $("#bm-research").innerHTML = benchResearchPanel(b);
}
