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
  try { d = await api("/analytics"); } catch (e) { d = null; }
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
