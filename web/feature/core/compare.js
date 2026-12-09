/* feature/core/compare.js — split from app.js */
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

