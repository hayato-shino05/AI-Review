/* feature/eval.js — split from app.js */
"use strict";

/* ---------- Eval ---------- */
let _evalJobTimer = null;
async function renderEval() {
  view.innerHTML = head(t("page.eval"), t("page.eval.note")) +
    `<div class="toolbar" style="margin-bottom:14px">
      <button class="btn btn-primary btn-sm" id="ev-run">${t("ev.run")}</button>
      <span class="t-meta" id="ev-job-status"></span>
    </div>` +
    panel(t("ev.recall_judge"), t("ev.recall_judge.note"), `<div class="toolbar" style="margin-bottom:8px">
        <div style="flex:1;min-width:280px"><div class="faint" style="font-size:12px;margin-bottom:4px">${t("ev.recall_lbl")}</div><div id="ev-recall" class="bars"></div></div>
        <div style="flex:1;min-width:280px"><div class="faint" style="font-size:12px;margin-bottom:4px">${t("ev.judge_lbl")}</div><div id="ev-judge" class="bars"></div></div>
      </div>`) +
    `<div id="ev-compare"></div>` +
    `<div id="ev-runs">${skel(5)}</div>` +
    `<div id="ev-cases">${skel(4)}</div>` +
    `<div id="ev-specs">${skel(2)}</div>` +
    `<div id="ev-analytics"></div>`;
  $("#ev-run").onclick = startEvalRun;
  pollEvalJobs();
  loadAnalytics();
  try {
    const d = await api("/eval");
    setConn("ok");
    renderEvalData(d);
  } catch (e) {
    setConn("err");
    ["#ev-recall", "#ev-judge", "#ev-runs", "#ev-cases", "#ev-specs"].forEach(s => {
      const el = $(s);
      if (el) el.innerHTML = errBox(t("err.eval"));
    });
  }
}

function evalJobRunning(job) {
  return job && /run|pend|progress|active|queued/i.test(String(job.status || ""));
}
async function pollEvalJobs() {
  clearInterval(_evalJobTimer); _evalJobTimer = null;
  const btn = $("#ev-run"), status = $("#ev-job-status");
  if (!btn) return;
  let jobs = null;
  try { jobs = await api("/eval/jobs"); } catch (e) { jobs = null; }
  const jobList = Array.isArray(jobs) ? jobs
    : (jobs && Array.isArray(jobs.jobs) ? jobs.jobs : null);
  const running = jobList ? jobList.find(evalJobRunning) : null;
  if (running) {
    btn.disabled = true;
    if (status) status.textContent = t("ev.job", { id: running.job_id ?? running.pid ?? "?", status: running.status });
    _evalJobTimer = setInterval(() => { if (!document.hidden) pollEvalJobs(); }, 5000);
    _resumePoll = pollEvalJobs;
  } else {
    btn.disabled = false;
    if (status) status.textContent = "";
    _resumePoll = null;
  }
}
async function startEvalRun() {
  const btn = $("#ev-run"), status = $("#ev-job-status");
  btn.disabled = true;
  if (status) status.textContent = t("ev.running");
  try {
    const r = await fetch(API + "/eval/run", { method: "POST", headers: { Accept: "application/json" } });
    const d = await r.json().catch(() => ({}));
    if (r.status === 409 || r.status === 429) {
      toast(d.error || t("ev.busy"), "err");
      if (status) status.textContent = d.error || t("ev.busy");
    } else if (!r.ok) {
      toast(t("err.eval_run"), "err");
      if (status) status.textContent = "";
      btn.disabled = false;
      return;
    } else {
      toast(t("toast.eval_started", { id: d.job_id ?? "" }), "ok");
    }
  } catch (e) {
    toast(t("err.eval_run"), "err");
    if (status) status.textContent = "";
    btn.disabled = false;
    return;
  }
  pollEvalJobs();
}

async function loadAnalytics() {
  const host = $("#ev-analytics"); if (!host) return;
  let d = null;
  try { d = await api("/analytics?compact=true"); } catch (e) { d = null; }
  if (!d) { host.innerHTML = ""; return; }   // endpoint absent → hide section entirely
  host.innerHTML = renderAnalytics(d);
}

function renderAnalytics(d) {
  const sev = d.findings_by_severity || {};
  const SEV_KEYS = ["p0", "p1", "p2", "p3"];
  const SEV_COLORS = { p0: "var(--err)", p1: "var(--err)", p2: "var(--warn)", p3: "var(--text-3)" };
  const sevTotal = SEV_KEYS.reduce((n, k) => n + (Number(sev[k]) || 0), 0);
  let acc = 0;
  const stops = [];
  for (const k of SEV_KEYS) {
    const v = Number(sev[k]) || 0;
    if (!v || !sevTotal) continue;
    const from = (acc / sevTotal) * 100, to = ((acc + v) / sevTotal) * 100;
    stops.push(`${SEV_COLORS[k]} ${from.toFixed(2)}% ${to.toFixed(2)}%`);
    acc += v;
  }
  const sevDonut = sevTotal
    ? `<div class="sev-donut" style="background:conic-gradient(${stops.join(",")})" role="img"
        aria-label="${esc(t("an.findings"))}: ${SEV_KEYS.filter(k => sev[k]).map(k => "P" + k[1].toUpperCase() + " " + fmtNum(sev[k])).join(", ")}">
        <span class="donut-num">${fmtNum(sevTotal)}</span></div>`
    : `<span class="faint">${esc(t("an.findings_none"))}</span>`;
  const sevLegend = sevTotal
    ? `<div class="sev-leg-list">${SEV_KEYS.filter(k => Number(sev[k]) > 0).map(k =>
        `<div class="sev-leg"><i style="background:${SEV_COLORS[k]}"></i>P${k[1].toUpperCase()} <b class="mono">${fmtNum(sev[k])}</b></div>`).join("")}</div>`
    : "";
  const days = (d.reviews_per_day || []).slice(-30);
  const maxDay = Math.max(...days.map(x => x.count || 0), 1);
  const step = Math.ceil(days.length / 10) || 1;
  const spark = days.length ? `<div class="bars" style="height:56px">${days.map((x, i) =>
    `<div class="bar-col" title="${esc(x.date)}: ${fmtNum(x.count)}"><div class="bar ${i === days.length - 1 ? "latest" : ""}" style="height:${Math.max(2, ((x.count || 0) / maxDay) * 100)}%"></div><span class="bar-x">${i % step === 0 ? esc(String(x.date || "").slice(5)) : ""}</span></div>`).join("")}</div>`
    : '<span class="faint">—</span>';
  const stat = (label, val, sub) =>
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num" style="font-size:20px">${val}</span><span class="s-sub">${sub || ""}</span></div>`;
  const repos = (d.top_repos || []).slice(0, 8);
  const models = Object.entries(d.model_usage || {}).slice(0, 10);
  const sr = d.success_rate;
  return panel(t("an.title"), t("an.note"),
    `<div class="stats" style="border-bottom:1px solid var(--line)">
      ${stat(t("an.reviews"), fmtNum(d.reviews_total))}
      ${stat(t("an.success"), fmtPct(sr),
        sr == null ? "" : `<span style="display:inline-block;width:72px;height:4px;background:var(--bg-sunken);border-radius:2px;vertical-align:middle;margin-right:6px"><span style="display:block;height:100%;width:${Math.round(Math.min(1, Math.max(0, sr)) * 100)}%;background:${sr >= 0.8 ? "var(--ok)" : "var(--accent)"}"></span></span>`)}
      ${stat(t("an.avg_dur"), fmtDur(d.avg_duration_s))}
    </div>
    <div class="an-grid">
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${t("an.findings")}</div>
        <div style="display:flex;gap:18px;align-items:center">${sevDonut}${sevLegend}</div>
      </div>
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${t("an.per_day")}</div>
        ${spark}
      </div>
      <div style="padding:10px 0">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${t("an.top_repos")}</div>
        ${repos.length ? `<table class="tbl"><tbody>${repos.map(r => `<tr><td class="mono nowrap" style="font-size:11.5px">${esc(r.repo)}</td><td class="num dim">${fmtNum(r.count)}</td></tr>`).join("")}</tbody></table>` : '<span class="faint">—</span>'}
      </div>
      <div style="padding:10px 0">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${t("an.models")}</div>
        ${models.length ? `<div class="chain">${models.map(([m, c]) => `<span class="link" title="${esc(m)}">${esc(m)} <span class="faint">×${fmtNum(c)}</span></span>`).join("")}</div>` : '<span class="faint">—</span>'}
      </div>
    </div>`) + (hasTokenData(d) ? tokenUsagePanel(d.tokens) : "");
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
  const hasFlaky = runs.some(r => (r.flaky_count || 0) > 0);
  const tierText = r => {
    const ts = r.tier_stats;
    if (!ts || typeof ts !== "object") return "";
    const parts = Object.entries(ts).map(([k, v]) =>
      `${esc(k)} ${fmtNum(v && v.passed)}/${fmtNum(v && v.cases)}`);
    return parts.length ? `<div class="faint" style="font-size:11px">${parts.join(" · ")}</div>` : "";
  };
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
      ${hasFlaky ? `<th title="${esc(t("ev.tiers"))}">${t("th.flaky")}</th>` : ""}
      ${hasTok ? `<th>${esc(t("th.tokens"))}</th>` : ""}
    </tr></thead><tbody>${runsDesc.slice(wr.start, wr.end).map(r => `<tr>
      <td class="nowrap faint mono" style="font-size:11px">${esc((r.run_at || "").slice(5, 19).replace("T", " "))}</td>
      <td class="dim">${esc(r.mode || "—")}</td>
      <td class="num">${fmtNum(r.total_cases)}${tierText(r)}</td>
      <td class="score ${r.recall_rate == null ? "" : r.recall_rate >= 0.99 ? "ok" : r.recall_rate >= 0.8 ? "mid" : "bad"}">${fmtPct(r.recall_rate)}</td>
      <td class="num">${fmtNum(r.caught_p1)}/${fmtNum(r.total_p1)}</td>
      <td class="num">${fmtNum(r.false_positives)}</td>
      <td class="num">${r.judge_score == null ? "—" : r.judge_score.toFixed(2)}</td>
      <td class="dim nowrap">${fmtDur(r.duration_seconds)}</td>
      ${hasFlaky ? `<td class="num ${r.flaky_count ? "bad" : "dim"}">${r.flaky_count ? fmtNum(r.flaky_count) : "—"}</td>` : ""}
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
