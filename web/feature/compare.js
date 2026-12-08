/* feature/compare.js — split from app.js */
"use strict";

/* ---------- A/B run comparison (eval + benchmark) ---------- */
const _cmpSel = {};   // viewKey -> {a: idx, b: idx} into chronological runs
const _runTok = r => (r.tokens && _num(r.tokens.total_tokens)) || 0;
const _runLabel = (r, i) =>
  `${(r.run_at || "").slice(5, 19).replace("T", " ")} · ${r.mode || "—"} · #${i + 1}`;

function runComparePanelHtml(runs, viewKey) {
  if (!runs.length) return "";
  const st = _cmpSel[viewKey] || {};
  const n = runs.length;
  const a = (st.a != null && st.a >= 0 && st.a < n) ? st.a : Math.max(0, n - 2);
  const b = (st.b != null && st.b >= 0 && st.b < n) ? st.b : n - 1;
  const A = runs[a], B = runs[b];
  const sel = (which, idx) => `<select class="set-input set-select cmp-sel" data-view="${esc(viewKey)}" data-which="${which}" aria-label="${esc(which === "a" ? t("cmp.a") : t("cmp.b"))}">` +
    runs.map((r, j) => `<option value="${j}"${j === idx ? " selected" : ""}>${esc(_runLabel(r, j))}</option>`).join("") + `</select>`;
  const num = v => v == null ? null : Number(v);
  const dCell = (av, bv, fmt) => {
    const d = (num(bv) != null && num(av) != null) ? num(bv) - num(av) : null;
    return `<td class="num">${fmt(bv)}</td><td class="num faint">${fmt(av)}</td>` +
      `<td class="num">${d == null ? "—" : (d > 0 ? "+" : "") + fmt(d)}</td>`;
  };
  const fPct = v => v == null ? "—" : fmtPct(v);
  const fJ = v => v == null ? "—" : Number(v).toFixed(2);
  const fN = v => v == null ? "—" : fmtNum(v);
  const fTok = v => v ? fmtCompact(v) : "—";
  const p1r = r => (r.total_p1 ? r.caught_p1 / r.total_p1 : null);
  const hasTok = runs.some(r => _runTok(r) > 0);
  const row = (label, bHtml) => `<tr><td class="dim nowrap">${esc(label)}</td>${bHtml}</tr>`;
  const body =
    row(t("th.recall"), dCell(A.recall_rate, B.recall_rate, fPct)) +
    row(t("th.judge"), dCell(A.judge_score, B.judge_score, fJ)) +
    row(t("th.cases"), dCell(A.total_cases, B.total_cases, fN));
  // p1 shows caught/total plus rate delta — build manually for clarity
  const p1Row = `<tr><td class="dim nowrap">${esc(t("th.p1"))}</td>` +
    `<td class="num">${fmtNum(B.caught_p1)}/${fmtNum(B.total_p1)}</td>` +
    `<td class="num faint">${fmtNum(A.caught_p1)}/${fmtNum(A.total_p1)}</td>` +
    `<td class="num">${p1r(A) == null || p1r(B) == null ? "—" :
      ((p1r(B) - p1r(A)) >= 0 ? "+" : "") + ((p1r(B) - p1r(A)) * 100).toFixed(1) + "pt"}</td></tr>`;
  const fpRow = `<tr><td class="dim nowrap">${esc(t("th.fp"))}</td>` +
    `<td class="num">${fmtNum(B.false_positives)}</td><td class="num faint">${fmtNum(A.false_positives)}</td>` +
    `<td class="num">${num(A.false_positives) == null || num(B.false_positives) == null ? "—" :
      (num(B.false_positives) - num(A.false_positives) >= 0 ? "+" : "") + (num(B.false_positives) - num(A.false_positives))}</td></tr>`;
  const durRow = `<tr><td class="dim nowrap">${esc(t("th.duration"))}</td>` +
    `<td class="num">${fmtDur(B.duration_seconds)}</td><td class="num faint">${fmtDur(A.duration_seconds)}</td>` +
    `<td class="num">${num(A.duration_seconds) == null || num(B.duration_seconds) == null ? "—" :
      fmtDur(num(B.duration_seconds) - num(A.duration_seconds))}</td></tr>`;
  const tokRow = hasTok ? `<tr><td class="dim nowrap">${esc(t("th.tokens"))}</td>` +
    `<td class="num">${fTok(_runTok(B))}</td><td class="num faint">${fTok(_runTok(A))}</td>` +
    `<td class="num">${_runTok(A) && _runTok(B) ? fmtCompact(_runTok(B) - _runTok(A)) : "—"}</td></tr>` : "";
  return panel(t("cmp.title"), t("cmp.note"),
    `<div class="toolbar" style="margin-bottom:10px">
      <span class="faint" style="font-size:12px">${esc(t("cmp.a"))}</span>${sel("a", a)}
      <span class="faint" style="font-size:12px">${esc(t("cmp.b"))}</span>${sel("b", b)}
    </div>
    <table class="tbl"><thead><tr>
      <th></th><th>${esc(t("cmp.b"))}</th><th>${esc(t("cmp.a"))}</th><th>${esc(t("cmp.delta"))}</th>
    </tr></thead><tbody>${body}${p1Row}${fpRow}${durRow}${tokRow}</tbody></table>`);
}

function bindRunCompare(host, runs, viewKey) {
  host.querySelectorAll(".cmp-sel").forEach(sel => sel.addEventListener("change", () => {
    (_cmpSel[viewKey] = _cmpSel[viewKey] || {})[sel.dataset.which] = +sel.value;
    host.innerHTML = runComparePanelHtml(runs, viewKey);
    bindRunCompare(host, runs, viewKey);
  }));
}

function renderEvalData(d) {
  _evalData = d;
  const runs = (d.runs || []).filter(r => r.kind === "run");
  const recent = runs.slice(-24);
  const lbls = recent.map(r => (r.run_at || "").slice(0, 16));
  const rEl = $("#ev-recall"), jEl = $("#ev-judge");
  if (rEl) rEl.innerHTML = recent.length
    ? lineChart({ labels: lbls, height: 130, fmt: fmtPct, aria: t("ev.recall_lbl"),
        series: [{ values: recent.map(r => r.recall_rate) }] })
    : empty(t("empty.no_runs"));
  if (jEl) jEl.innerHTML = recent.length
    ? lineChart({ labels: lbls, height: 130, fmt: v => (v ?? 0).toFixed(1), aria: t("ev.judge_lbl"),
        series: [{ values: recent.map(r => r.judge_score) }] })
    : empty(t("empty.no_judge"));

  const cmpHost = $("#ev-compare");
  if (cmpHost) {
    cmpHost.innerHTML = runComparePanelHtml(runs, "eval");
    bindRunCompare(cmpHost, runs, "eval");
  }

  const hasTok = runs.some(r => _runTok(r) > 0);
  const runsDesc = [...runs].reverse();
  const wr = pageWin(runsDesc.length, _evPg.runs); _evPg.runs = wr.p;
  $("#ev-runs").innerHTML = panel(t("ev.ledger"), t("ev.ledger.note", { n: runs.length }),
    runs.length ? `<table class="tbl"><thead><tr>
      <th>${t("th.run_at")}</th><th>${t("th.mode")}</th><th>${t("th.cases")}</th>
      <th title="${esc(t("tip.recall_col"))}">${t("th.recall")}</th>
      <th title="${esc(t("tip.p1_col"))}">${t("th.p1")}</th>
      <th title="${esc(t("tip.fp_col"))}">${t("th.fp")}</th>
      <th title="${esc(t("tip.judge_col"))}">${t("th.judge")}</th>
      <th title="${esc(t("tip.duration_col"))}">${t("th.duration")}</th>
      ${hasTok ? `<th>${esc(t("th.tokens"))}</th>` : ""}
    </tr></thead><tbody>${runsDesc.slice(wr.start, wr.end).map(r => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}</td>
      <td class="dim">${esc(r.mode || "—")}</td>
      <td class="num">${fmtNum(r.total_cases)}</td>
      <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
      <td class="num">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
      <td class="num">${fmtNum(r.false_positives)}</td>
      <td class="num">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
      <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
      ${hasTok ? `<td class="num dim nowrap">${_runTok(r) ? fmtCompact(_runTok(r)) : "—"}</td>` : ""}
    </tr>`).join("")}</tbody></table>` + pagerHtml(runsDesc.length, _evPg.runs)
      : empty(t("empty.eval_runs"),
      `<div class="e-hint">${esc(t("empty.eval_runs.hint"))}</div>`));
  bindPager($("#ev-runs .panel") || $("#ev-runs"), runsDesc.length,
    () => _evPg.runs, p => { _evPg.runs = p; }, () => { if (_evalData) renderEvalData(_evalData); });

  const casesDesc = [...(d.case_files || [])].reverse();
  const wc = pageWin(casesDesc.length, _evPg.cases); _evPg.cases = wc.p;
  $("#ev-cases").innerHTML = panel(t("ev.verdicts"), t("ev.verdicts.note"),
    casesDesc.length ? `<table class="tbl"><thead><tr><th>${t("th.file")}</th><th>${t("th.cases")}</th><th>${t("th.kept")}</th><th>${t("th.dropped")}</th><th>${t("th.confirmed")}</th><th>${t("th.refuted")}</th></tr></thead><tbody>${casesDesc.slice(wc.start, wc.end).map(c => {
      const s = c.stats || {};
      return `<tr><td class="mono" style="font-size:11.5px">${esc(c.file)}</td><td class="num">${s.cases ?? "—"}</td><td class="num">${fmtNum(s.kept)}</td><td class="num dim">${fmtNum(s.dropped)}</td><td class="num" style="color:var(--ok)">${fmtNum(s.confirmed)}</td><td class="num dim">${fmtNum(s.refuted)}</td></tr>`;
    }).join("")}</tbody></table>` + pagerHtml(casesDesc.length, _evPg.cases)
      : empty(t("empty.case_files")));
  bindPager($("#ev-cases .panel") || $("#ev-cases"), casesDesc.length,
    () => _evPg.cases, p => { _evPg.cases = p; }, () => { if (_evalData) renderEvalData(_evalData); });

  const specs = d.specs || [];
  $("#ev-specs").innerHTML = panel(t("ev.specs"), t("ev.specs.note", { n: specs.length }),
    specs.length ? `<div class="chain">${specs.map(s => `<span class="link" title="${esc(t("tip.spec_suite"))}">${esc(s.name)}</span>`).join("")}</div>`
      : empty(t("empty.specs")));
}
