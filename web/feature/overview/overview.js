/* feature/overview.js — split from app.js */
"use strict";

/* ---------- Now (service state + analytics, gộp từ Stats cũ) ---------- */
async function renderOverview() {
  view.innerHTML = head(t("page.overview"), t("page.overview.note")) +
    `<div class="ov-status">
      <span class="ov-state" id="ov-state"><span class="dot"></span><span id="ov-state-text">—</span></span>
      <span class="ov-sub" id="ov-sub"></span>
    </div>` +
    `<div class="panel"><div id="ov-stats">${skel(4)}</div></div>` +
    statsTabsHtml() +
    `<div id="st-body">${skel(6)}</div>` +
    panel(t("ov.verdicts"), t("ov.verdicts.note"), `<div id="ov-verdicts">${skel(3)}</div>`) +
    panel(t("ov.queue"), t("ov.queue.note"), `<div id="ov-queue">${skel(3)}</div>`) +
    panel(t("ov.breakers"), t("ov.breakers.note"), `<div id="ov-breakers">${skel(4)}</div>`) +
    panel(t("ov.chain"), t("ov.chain.note"), `<div id="ov-chain">${skel(1)}</div>`) +
    panel(t("ov.events"), t("ov.events.note"), `<div id="ov-events">${skel(3)}</div>`);
  bindStatsTabs();
  pollTimer = pollEvery(async () => { await loadOverviewData(); await loadStatsView(); }, 10000);
  tickTimer = setInterval(tickElapsed, 1000);
  loadOverviewData();
  loadStatsView();
}

function tickElapsed() {
  document.querySelectorAll("[data-since]").forEach(el => {
    el.textContent = fmtDur(Date.now() / 1000 - Number(el.dataset.since));
  });
  // Live "last updated Xs ago" tooltip on panels whose refresh is failing.
  document.querySelectorAll(".panel.stale[data-ok-ts]").forEach(p => {
    const ts = Number(p.dataset.okTs);
    p.title = t("ov.stale", { ago: ts ? fmtDur((Date.now() - ts) / 1000) : "—" });
  });
}

/* Panels fed by loadOverviewData — dimmed + timestamped while refresh fails. */
let _ovLastOk = 0;
function ovPanels() {
  const out = [];
  for (const id of ["ov-queue", "ov-breakers", "ov-chain", "ov-events", "ov-verdicts"]) {
    const p = document.getElementById(id)?.closest(".panel");
    if (p) out.push(p);
  }
  const st = $("#ov-stats")?.closest(".panel");
  if (st) out.push(st);
  return out;
}

async function loadOverviewData() {
  try {
    const [ov, q, c, m, a, runs] = await Promise.all([
      api("/overview"), api("/queue"), api("/circuits"), api("/models"), api("/activity"),
      fetchRuns("?limit=60&findings=summary")]);
    if (!$("#ov-state")) return;   // view unmounted while fetching
    // fetchRuns soft-fails to null — reflect that partial failure as degraded
    // instead of reporting a clean "ok" link.
    const partial = runs === null;
    setConn(partial ? "err" : "ok");
    _ovLastOk = Date.now();
    ovPanels().forEach(p => {
      p.classList.remove("stale");
      p.dataset.okTs = String(_ovLastOk);
      p.removeAttribute("title");
    });
    if (partial) {
      const vp = document.getElementById("ov-verdicts")?.closest(".panel");
      if (vp) { vp.dataset.okTs = vp.dataset.okTs ?? "0"; vp.classList.add("stale"); }
    }
    renderStats(ov, q, c, a);
    renderVerdicts(runs);
    renderQueue(q);
    renderBreakers(c);
    renderChain(m);
    renderEvents(a);
  } catch (e) {
    setConn("err");
    const stEl = $("#ov-state");
    if (stEl) {
      stEl.classList.remove("is-degraded");
      const stTxt = $("#ov-state-text");
      if (stTxt) stTxt.textContent = t("ov.status.unknown");
    }
    ovPanels().forEach(p => {
      if (p.dataset.okTs == null) p.dataset.okTs = "0";
      p.classList.add("stale");
    });
    tickElapsed();
    ["ov-queue", "ov-breakers", "ov-chain", "ov-events", "ov-verdicts"].forEach(id => {
      const el = document.getElementById(id);
      if (el && !el.dataset.loaded) el.innerHTML = errBox(t("err.api"));
    });
    const ost = $("#ov-stats");
    if (ost && !ost.dataset.loaded) {
      ost.className = "";
      ost.innerHTML = errBox(t("err.api"));
      ost.dataset.loaded = "1";
    }
  }
}

function renderStats(ov, q, c, a) {
  const el = $("#ov-stats"); if (!el) return;
  el.dataset.loaded = "1";
  const active = q.items.filter(i => i.active).length;
  const pending = q.items.filter(i => i.pending_rerun).length;
  const open = c.models.filter(m => m.open).length;
  const errs = (a.counts || {}).ERROR || 0;
  // degraded = open breaker or errors in the last ~15min of the log tail
  const recentErrs = (Array.isArray(a.error_buckets) ? a.error_buckets : [])
    .slice(-15).reduce((n, b) => n + (b.count || 0), 0);
  const degraded = open > 0 || recentErrs > 0;
  const stateEl = $("#ov-state");
  if (stateEl) {
    stateEl.classList.toggle("is-degraded", degraded);
    const stTxt = $("#ov-state-text");
    if (stTxt) stTxt.textContent = t(degraded ? "ov.status.degraded" : "ov.status.ok");
  }
  const subEl = $("#ov-sub");
  if (subEl) subEl.textContent = t("ov.sub", {
    uptime: fmtDur(ov.uptime_seconds), pid: ov.pid, log: fmtBytes(ov.log_size) });
  el.className = "kpi-wrap";
  el.innerHTML = `<div class="kpi-grid">${[
    kpiCard({ label: t("stat.in_review"), value: active,
      sub: t("stat.reruns", { n: pending }), tip: t("tip.in_review") }),
    kpiCard({ label: t("stat.queue"), value: q.items.length, tip: t("tip.queue") }),
    kpiCard({ label: t("stat.breakers_open"), value: open,
      sub: t("stat.models", { n: c.models.length }), tip: t("tip.breakers") }),
    kpiCard({ label: t("stat.errors"), value: errs ? `<span class="bad">${errs}</span>` : errs,
      sub: fmtBytes(ov.log_size), tip: t("tip.errors") }),
  ].join("")}</div>`;
}

/* "Latest verdicts" — newest completed review per PR with its artifact verdict. */
function renderVerdicts(runs) {
  const el = $("#ov-verdicts"); if (!el) return;
  if (!Array.isArray(runs)) {
    if (!el.dataset.loaded) { el.innerHTML = errBox(t("err.api")); el.dataset.loaded = "1"; }
    return;
  }
  el.dataset.loaded = "1";
  const items = latestVerdicts(runs, 8);
  if (!items.length) { el.innerHTML = empty(t("empty.verdicts")); return; }
  el.innerHTML = `<table class="tbl"><tbody>${items.map(it => `<tr>
      <td>${verdictChipHtml(it.v)}</td>
      <td class="mono nowrap"><a href="${rvHref(it.repo, it.pr)}" title="${esc(it.repo)}">${esc(it.repo)} <span class="faint">#${esc(it.pr)}</span></a></td>
      <td class="mono faint t-xs">${it.v.score.toFixed(1)}/5</td>
      <td class="nowrap faint mono t-xs">${it.ts ? esc(fmtClock(it.ts)) : "—"}</td>
    </tr>`).join("")}</tbody></table>`;
}

function renderQueue(q) {
  const el = $("#ov-queue"); if (!el) return;
  el.dataset.loaded = "1";
  if (!q.items.length) { el.innerHTML = empty(t("empty.queue"),
    `<a class="e-action" href="#/logs">${esc(t("empty.open_stream"))}</a>`); return; }
  const now = Date.now() / 1000;
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.repo")}</th><th>${t("th.pr")}</th><th>${t("th.state")}</th><th>${t("th.elapsed")}</th><th>${t("th.rerun")}</th>
    </tr></thead><tbody>${q.items.map(i => {
      const pr = (i.api_url.match(/\/pulls\/(\d+)/) || [])[1] || "";
      const repoFull = i.repo_full || i.key;
      const repoShort = i.repo || repoFull;
      const detailHref = pr ? `#/reviews/${encodeURIComponent(repoFull)}/${pr}`
                            : `#/reviews?q=${encodeURIComponent(repoShort)}`;
      const prHref = `#/reviews?q=${encodeURIComponent(repoShort + (pr ? " #" + pr : ""))}`;
      return `<tr>
        <td class="mono nowrap"><a href="${detailHref}" title="${esc(repoFull)}">${esc(repoShort)}</a></td>
        <td class="mono">${pr ? `<a href="${prHref}">#${esc(pr)}</a>` : "—"}</td>
        <td><span class="st ${i.active ? "st-run" : "st-idle"}">${i.active ? t("st.running") : t("st.idle")}</span></td>
        <td class="mono nowrap" ${i.active ? `data-since="${now}"` : ""}>${i.active ? "0s" : "—"}</td>
        <td>${i.pending_rerun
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
      <span class="b-state" title="${esc(m.open ? t("tip.breaker_open") : t("tip.breaker_closed"))}">${m.open ? `${t("st.queued")} ${fmtDur(m.remaining_seconds)}` : t("st.idle")}</span>
      <span class="b-kind" title="${esc(t("tip.breaker_kind"))}">${esc(m.kind)}</span>
    </div>`;
  }).join("");
}

function renderChain(m) {
  const el = $("#ov-chain"); if (!el) return;
  el.dataset.loaded = "1";
  const links = [];
  if (m.primary) links.push(`<span class="link primary" title="${esc(t("tip.chain_primary"))}">${esc(m.primary)}</span>`);
  (m.fallbacks || []).forEach((f, i) => links.push(`<span class="link" title="${esc(t("tip.chain_fallback", { n: i + 1 }))}">${esc(f)}</span>`));
  el.innerHTML = links.length ? `<div class="chain">${links.join("")}</div>`
    : empty(t("empty.chain"));
}

function renderEvents(a) {
  const el = $("#ov-events"); if (!el) return;
  el.dataset.loaded = "1";
  const buckets = Array.isArray(a.error_buckets) ? a.error_buckets.slice(-60) : [];
  const maxErr = Math.max(1, ...buckets.map(b => b.count || 0));
  const errChart = buckets.length
    ? `<div class="faint t-sm mb-xs" title="${esc(t("tip.ov_err_bars"))}">${esc(t("ov.err_bars"))}</div>
       <div class="bars bars-xs mb-md">${buckets.map((b, i) =>
         `<div class="bar-col" title="${esc(fmtClock(b.ts))}: ${fmtNum(b.count)}"><div class="bar err${i === buckets.length - 1 ? " latest" : ""}" style="height:${Math.max(4, ((b.count || 0) / maxErr) * 100)}%"></div></div>`).join("")}</div>`
    : "";
  const rows = (a.events || []).filter(e => e.level !== "DEBUG").slice(0, 12);
  el.innerHTML = errChart + (!rows.length ? empty(t("empty.events"),
    `<a class="e-action" href="#/logs">${esc(t("empty.open_stream"))}</a>`)
    : `<div class="tl">${rows.map(e => `<div class="tl-row">
        <span class="tl-time">${esc(fmtClock(e.ts) || e.time.slice(11))}</span>
        <span class="tl-lvl lvl-${e.level}"${lvlTitle(e.level) ? ` title="${esc(lvlTitle(e.level))}"` : ""}>${e.level}</span>
        <span class="tl-msg${e.level === "ERROR" || e.level === "CRITICAL" ? " err" : ""}" title="${esc(e.message)}">${esc(e.message)}</span>
      </div>`).join("")}</div>`);
}
