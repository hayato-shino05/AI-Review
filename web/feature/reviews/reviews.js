/* feature/reviews.js — split from app.js */
"use strict";

/* ---------- Reviews ---------- */
const GH_DONE_RE = /published \d+ review finding|successfully updated pr body|review summary already published|review (completed|finished)/i;
const GH_REVIEW_RE = /reviewing pr|starting review/i;
const GH_PR_URL = (repo, pr) => `https://github.com/${encodeURIComponent(repo)}/pull/${encodeURIComponent(pr)}`;
const rvHref = (repo, pr) => `#/reviews/${encodeURIComponent(repo)}/${encodeURIComponent(pr)}`;

let _rvEvents = [];
let _rvRuns = null;   // null = /runs endpoint unavailable; [] = loaded, empty
let _rvPaused = null; // null = /paused not loaded yet; Map "repo#pr" -> {by, at}
let _rvInbox = [];    // last rendered inbox rows (used by the command palette)
let _rvFocus = -1;    // j/k row cursor inside the reviews inbox table

const prNum = (v) => (String(v ?? "").match(/\d+/) || [""])[0];
/* Compact relative age for row timestamps: 19m / 14h / 2d. */
function rvRel(ts) {
  if (!ts) return "—";
  const d = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (d < 60) return "<1m";
  if (d < 3600) return Math.floor(d / 60) + "m";
  if (d < 86400) return Math.floor(d / 3600) + "h";
  return Math.floor(d / 86400) + "d";
}
/* run.ts is an ISO-8601 string from review_run_store; tolerate unix seconds too. */
const runTs = (r) => {
  const v = r && r.ts;
  if (typeof v === "number") return v;
  const p = Date.parse(v);
  return Number.isNaN(p) ? 0 : p / 1000;
};
const repoTail = (r) => String(r || "").split("/").pop().toLowerCase();
function sameRepo(a, b) {
  a = String(a || "").toLowerCase(); b = String(b || "").toLowerCase();
  if (!a || !b) return false;
  if (a === b || a.endsWith("/" + b) || b.endsWith("/" + a)) return true;
  const sa = a.includes("/"), sb = b.includes("/");
  return (!sa || !sb) && repoTail(a) === repoTail(b);
}
function samePr(run, pr) {
  const rp = prNum(run.pr ?? run.pull_request ?? run.api_url ?? run.pr_number);
  return !!rp && rp === prNum(pr);
}

async function fetchRuns(qs) {
  try {
    const d = await api("/runs" + (qs || "?limit=200"));
    return Array.isArray(d) ? d : (d && Array.isArray(d.runs) ? d.runs : null);
  } catch (e) { return null; }
}

/* /paused is advisory: a failed fetch keeps the previous map, a successful
   one replaces it (empty list clears stale badges after /resume). */
async function fetchPaused() {
  try { return pausedMap(await api("/paused")); }
  catch (e) { return null; }
}
function pausedMap(d) {
  const m = new Map();
  const items = d && Array.isArray(d.items) ? d.items
    : (Array.isArray(d) ? d : []);
  for (const it of items) {
    const repo = String(it && it.repo || "");
    const pr = prNum(it && it.pr);
    if (!repo || !pr) continue;
    m.set(repo.toLowerCase() + "#" + pr, {
      by: String(it.paused_by || ""),
      at: it.paused_at || "",
    });
  }
  return m;
}
function pausedFor(repo, pr) {
  if (!_rvPaused) return null;
  const n = prNum(pr);
  if (!n) return null;
  const exact = _rvPaused.get(String(repo || "").toLowerCase() + "#" + n);
  if (exact) return exact;
  // Inbox repos may be a bare name while pause keys are owner/repo — fall
  // back to a repo-tail match (paused lists are small).
  for (const [k, v] of _rvPaused) {
    const [kr, kp] = k.split("#");
    if (kp === n && repo && sameRepo(kr, repo)) return v;
  }
  return null;
}
function pausedBadge(repo, pr) {
  const p = pausedFor(repo, pr);
  if (!p) return "";
  const ms = p.at ? Date.parse(p.at) : NaN;
  const when = Number.isFinite(ms) ? fmtClock(ms / 1000) : "";
  const tip = t("tip.paused", { by: p.by || "—", when: when || "—" });
  return ` <span class="paused" title="${esc(tip)}">${esc(t("rv.paused"))}</span>`;
}

/* Events arrive newest-first; the first recognizable marker wins. */
function statusFromEvents(events) {
  for (const e of events.slice(0, 80)) {
    const msg = e.message || "";
    if (e.level === "ERROR" || e.level === "CRITICAL") return { st: "failed" };
    if (GH_DONE_RE.test(msg)) {
      const m = msg.match(/published (\d+)/i);
      return { st: "done", findings: m ? +m[1] : null };
    }
    if (GH_REVIEW_RE.test(msg)) return { st: "reviewing" };
  }
  return { st: "" };
}
function runStatus(run) {
  const o = String(run.outcome || "").toLowerCase();
  if (/success|ok$|done|complet|finish/.test(o)) return "done";
  if (/fail|error|cancel|abort/.test(o)) return "failed";
  if (/run|progress|pend|active|review/.test(o)) return "reviewing";
  return o || "";
}
const stLabel = (st) => st === "reviewing" ? t("st.reviewing")
  : st === "done" ? t("st.done")
  : st === "failed" ? t("st.failed")
  : st === "merged" ? t("rv.state.merged")
  : st === "closed" ? t("rv.state.closed")
  : (st || "—");
const stClass = (st) => st === "reviewing" ? "st-run" : st === "done" ? "st-run"
  : st === "failed" ? "st-err" : "st-idle";

function runFindings(run) {
  if (!run) return null;
  // PR-closure records carry zeroed counts — show "—" instead of 0/0/0.
  if (run.command === "__close__") return null;
  if (run.p1_count != null || run.p2_count != null || run.p3_count != null)
    return { p1: run.p1_count ?? 0, p2: run.p2_count ?? 0, p3: run.p3_count ?? 0 };
  if (run.findings_count != null) return { total: run.findings_count };
  return null;
}
function findingsCell(f, evCount) {
  if (f && f.p1 != null) {
    // Only non-zero tiers, e.g. "P1 2 / P2 3"; a zero tier carries no signal.
    const parts = [["P1", f.p1], ["P2", f.p2], ["P3", f.p3]]
      .filter(([, n]) => +n > 0)
      .map(([p, n]) => `<span class="rv-fdn ${p.toLowerCase()}">${p} ${fmtNum(n)}</span>`);
    return parts.length
      ? `<span class="rv-fdns nowrap" title="${esc(t("tip.run_findings"))}">${parts.join('<span class="rv-dot">/</span>')}</span>`
      : `<span class="faint nowrap" title="${esc(t("tip.run_findings"))}">0</span>`;
  }
  const n = f ? f.total : evCount;
  return n == null ? '<span class="faint">—</span>' : `<span class="mono">${fmtNum(n)}</span>`;
}

let _rvRepoOptions = [];  // all repos seen in the inbox, for the filter select
let _rvInboxAll = [];     // unfiltered inbox rows (retrigger-all safety)

function rvOutcome() {
  const on = $("#rv-outcome .seg-btn.on");
  return (on && on.dataset.o) || "all";
}
function rvFilterOpts() {
  return {
    outcome: rvOutcome(),
    repo: ($("#rv-repo") || {}).value || "",
  };
}
/* `q` supports repo:/pr:/level: qualifiers; remaining tokens stay a text needle. */
function rvParseQuery(q) {
  const quals = { needle: "", repo: "", pr: "", level: "" };
  const rest = [];
  for (const tok of String(q || "").split(/\s+/)) {
    if (!tok) continue;
    const m = tok.match(/^(repo|pr|level):(.+)$/i);
    if (m) quals[m[1].toLowerCase()] = m[2];
    else rest.push(tok);
  }
  quals.needle = rest.join(" ").toLowerCase();
  return quals;
}
function rvHash(q, outcome, repo) {
  const p = new URLSearchParams();
  if (q) p.set("q", q);
  if (outcome && outcome !== "all") p.set("outcome", outcome);
  if (repo) p.set("repo", repo);
  const s = p.toString();
  return "#/reviews" + (s ? "?" + s : "");
}
function rvSyncHash() {
  const q = ($("#rv-filter") || {}).value || "";
  const { outcome, repo } = rvFilterOpts();
  history.replaceState(null, "", rvHash(q, outcome, repo));
  try { localStorage.setItem("rv_filter_q", q); } catch (err) { /* private mode */ }
}
/* Status used for outcome filtering — same resolution as renderInbox rows. */
function inboxGroupStatus(g) {
  const latestRun = (g.runs || []).slice().sort((a, b) => runTs(b) - runTs(a))[0] || null;
  return latestRun ? runStatus(latestRun) : statusFromEvents(g.events).st;
}
function syncRepoSelect() {
  const sel = $("#rv-repo"); if (!sel) return;
  const cur = sel.value;
  const opts = (_rvRepoOptions || []).slice();
  if (cur && !opts.includes(cur)) opts.unshift(cur);
  const label = opts.length ? t("rv.repo.n", { n: opts.length }) : t("rv.repo.all");
  const html = `<option value="">${esc(label)}</option>` +
    opts.slice(0, 60).map(r =>
      `<option value="${esc(r)}"${r === cur ? " selected" : ""}>${esc(r)}</option>`).join("");
  if (sel.innerHTML !== html) sel.innerHTML = html;  // skip no-op rebuilds (20s poll)
}

function buildInbox(q) {
  const groups = new Map();
  for (const e of _rvEvents) {
    if (!e.repo || !e.pr) continue;
    const k = e.repo + "|" + e.pr;
    let g = groups.get(k);
    if (!g) { g = { repo: e.repo, pr: e.pr, events: [], lastTs: 0 }; groups.set(k, g); }
    g.events.push(e);
    if ((e.ts || 0) > g.lastTs) g.lastTs = e.ts || 0;
  }
  if (_rvRuns) for (const r of _rvRuns) {
    const pr = prNum(r.pr ?? r.pull_request ?? r.api_url ?? r.pr_number);
    if (!pr) continue;
    let g = null;
    for (const cand of groups.values()) {
      if (samePr(r, cand.pr) && sameRepo(r.repo, cand.repo)) { g = cand; break; }
    }
    if (!g) {
      g = { repo: String(r.repo || ""), pr, events: [], lastTs: 0, runOnly: true };
      groups.set(g.repo + "|" + g.pr, g);
    }
    (g.runs = g.runs || []).push(r);
    const ts = runTs(r);
    if (ts > g.lastTs) g.lastTs = ts;
  }
  const quals = rvParseQuery(q);
  const { outcome, repo } = rvFilterOpts();
  const all = [...groups.values()];
  _rvRepoOptions = [...new Set(all.map(g => g.repo).filter(Boolean))].sort();
  all.sort((a, b) => b.lastTs - a.lastTs);
  _rvInboxAll = all;   // unfiltered — retrigger-all must not miss hidden rows
  const lvl = quals.level.toUpperCase();
  const rows = all.filter(g => {
    if (repo && !sameRepo(g.repo, repo)) return false;
    if (quals.repo && !sameRepo(g.repo, quals.repo)) return false;
    if (quals.pr && prNum(g.pr) !== prNum(quals.pr)) return false;
    if (lvl && !g.events.some(e => String(e.level || "").toUpperCase() === lvl)) return false;
    if (outcome === "success" && inboxGroupStatus(g) !== "done") return false;
    if (outcome === "failure" && inboxGroupStatus(g) !== "failed") return false;
    return !quals.needle || (g.repo + " " + g.pr + " " +
      g.events.map(e => e.message).join(" ")).toLowerCase().includes(quals.needle);
  });
  return rows;
}

/* Inbox sections — fixed action order, empty sections hidden. All start open
   (the operator collapses what they don't need); state survives the 20s poll. */
const RV_SEC_ORDER = ["needs", "running", "done", "closed"];
const _rvSecState = new Map();  // section -> open
/* The merged/closed tail and empty sections start collapsed; an explicit
   toggle wins for the rest of the session. */
const rvSecOpen = (k, n) => _rvSecState.has(k) ? _rvSecState.get(k) !== false
  : n > 0 && k !== "closed";

function inboxSectionOf(g) {
  const latestRun = (g.runs || []).slice().sort((a, b) => runTs(b) - runTs(a))[0] || null;
  if (!latestRun) {
    const st = statusFromEvents(g.events).st;
    return st === "failed" ? "needs" : st === "reviewing" ? "running" : "done";
  }
  const st = runStatus(latestRun);
  if (st === "merged" || st === "closed") return "closed";
  if (st === "failed") return "needs";
  if (st === "reviewing") return "running";
  // A finished review with P0 findings still blocks merge — keep it in "Needs you".
  if (+latestRun.p0_count > 0) return "needs";
  return "done";
}

/* One "merge status" cluster: status + verdict + paused in a single cell. */
function inboxStateHtml(st, latestRun, vv) {
  if (st === "failed") {
    const err = String((latestRun && latestRun.error) || "");
    return `<span class="vchip req"${err ? ` title="${esc(err)}"` : ""}>${esc(stLabel("failed"))}${err ? " ⚠" : ""}</span>`;
  }
  if (st === "merged") return `<span class="vchip ok">${esc(t("rv.state.merged"))}</span>`;
  if (st === "closed") return `<span class="vchip">${esc(t("rv.state.closed"))}</span>`;
  if (st === "reviewing") return `<span class="vchip run">${esc(stLabel("reviewing"))}</span>`;
  // Done: the verdict is the status; a P0 without a verdict still flags "needs you".
  if (vv) return verdictChipHtml(vv.v);
  if (latestRun && +latestRun.p0_count > 0) return sevBadge("P0");
  return `<span class="vchip">${esc(st ? stLabel(st) : "—")}</span>`;
}

function inboxRowHtml(g) {
  const latestRun = (g.runs || []).slice().sort((a, b) => runTs(b) - runTs(a))[0] || null;
  const evSt = statusFromEvents(g.events);
  const st = latestRun ? runStatus(latestRun) : evSt.st;
  const lastTs = Math.max(g.lastTs || 0, latestRun ? runTs(latestRun) : 0);
  const vv = latestVerdicts(g.runs, 1)[0] || null;
  const author = String((latestRun && latestRun.author) || "");
  const av = `<span class="rv-av" aria-hidden="true">${esc((author || repoTail(g.repo) || "?").slice(0, 2).toUpperCase())}</span>`;
  const stats = _rvPrStats.get(_rvPrKey(g.repo, g.pr));
  const title = (stats && stats.title) || `${g.repo} #${g.pr}`;
  const meta = [`<span class="rv-by">${esc(author || repoTail(g.repo) || "—")}</span>`,
    `<span class="mono">${esc(repoTail(g.repo))}#${esc(g.pr)}</span>`];
  if (latestRun || evSt.findings != null) meta.push(findingsCell(runFindings(latestRun), evSt.findings));
  const nums = stats && (stats.additions != null || stats.deletions != null)
    ? `<span class="diff-nums"><span class="pr-add">+${fmtNum(stats.additions ?? 0)}</span> <span class="pr-del">−${fmtNum(stats.deletions ?? 0)}</span></span>`
    : "";
  return `<tr>
    <td class="rv-av-cell">${av}</td>
    <td class="rv-main">
      <div class="rv-main-t"><a class="rv-title" href="${rvHref(g.repo, g.pr)}" title="${esc(title)}">${esc(title)}</a></div>
      <div class="rv-meta">${meta.join(", ")}</div>
    </td>
    <td class="rv-state nowrap">${inboxStateHtml(st, latestRun, vv)}${pausedBadge(g.repo, g.pr)}</td>
    <td class="rv-nums nowrap">${nums}</td>
    <td class="rv-age nowrap">${esc(rvRel(lastTs))}</td>
    <td class="rv-act nowrap"><button class="btn btn-ghost btn-sm rv-re" title="${esc(t("tip.retrigger"))}" aria-label="${esc(t("tip.retrigger"))}" data-repo="${esc(g.repo)}" data-pr="${esc(g.pr)}">${morphSvg(MORPH.refresh)}</button></td>
  </tr>`;
}

/* Row diff stats and PR title come from /pr, which is a GitHub call — fetch
   lazily, once per PR per page session, for a bounded slice of the inbox. */
const _rvPrStats = new Map();   // "repo|pr" -> {title, additions, deletions} | null
const _rvPrBusy = new Set();
const RV_STATS_PER_RENDER = 8;
const RV_STATS_SESSION_CAP = 20;
let _rvStatsFetched = 0;

function _rvPrKey(repo, pr) { return String(repo || "").toLowerCase() + "|" + prNum(pr); }

function loadInboxPrStats(rows) {
  if (_rvStatsFetched >= RV_STATS_SESSION_CAP) return;
  const todo = [];
  for (const g of rows) {
    if (_rvStatsFetched + todo.length >= RV_STATS_SESSION_CAP) break;
    // Collapsed sections are not being read — don't spend a GitHub call on them.
    if (!rvSecOpen(inboxSectionOf(g), 1)) continue;
    const key = _rvPrKey(g.repo, g.pr);
    if (_rvPrStats.has(key) || _rvPrBusy.has(key)) continue;
    todo.push([key, g.repo, prNum(g.pr)]);
    if (todo.length >= RV_STATS_PER_RENDER) break;
  }
  if (!todo.length) return;
  _rvStatsFetched += todo.length;
  todo.forEach(([key]) => _rvPrBusy.add(key));
  Promise.all(todo.map(([key, repo, pr]) =>
    api(`/pr?repo=${encodeURIComponent(repo)}&pr=${encodeURIComponent(pr)}&patches=summary`)
      .then(d => {
        const m = d && d.meta;
        _rvPrStats.set(key, m ? { title: m.title || "", additions: m.additions, deletions: m.deletions } : null);
      })
      .catch(() => _rvPrStats.set(key, null))
      .finally(() => _rvPrBusy.delete(key))
  )).then(() => { if (_rvInbox.length) renderInbox(_rvInbox); });
}

function renderInbox(rows) {
  const el = $("#rv-inbox"); if (!el) return;
  el.dataset.loaded = "1";
  const filtered = rvFilterOpts().outcome !== "all" || !!rvFilterOpts().repo || !!($("#rv-filter") || {}).value;
  if (!rows.length) { el.innerHTML = empty(filtered ? t("empty.inbox_filter") : t("empty.inbox"),
    `<a class="e-action" href="#/logs">${esc(t("empty.open_stream"))}</a>`); _rvInbox = []; return; }
  _rvInbox = rows;
  const groups = { needs: [], running: [], done: [], closed: [] };
  for (const g of rows.slice(0, 100)) groups[inboxSectionOf(g)].push(g);
  // Every section renders, empty included: a zero count tells the operator
  // there is nothing to do, which a hidden section cannot.
  el.innerHTML = RV_SEC_ORDER.map(k => {
    const open = rvSecOpen(k, groups[k].length);
    return `<section class="rv-sec rv-sec-${k}">
      <button type="button" class="rv-sec-head" data-sec="${k}" aria-expanded="${open ? "true" : "false"}">
        <span class="rv-sec-chev" aria-hidden="true">▾</span>
        <span class="rv-sec-title">${esc(t("rv.sec." + k))}</span>
        <span class="rv-sec-count">${groups[k].length}</span>
      </button>
      <div class="rv-sec-body"${open ? "" : " hidden"}>${groups[k].length
        ? `<table class="tbl rv-inbox-tbl"><tbody>${groups[k].map(inboxRowHtml).join("")}</tbody></table>`
        : ""}</div>
    </section>`;
  }).join("");
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); retrigger(b.dataset.repo, b.dataset.pr, b); });
  // Clicking anywhere on the row (except links/buttons) opens the PR detail.
  el.querySelectorAll("tbody tr").forEach(tr => tr.onclick = (ev) => {
    const a = tr.querySelector("a.rv-title");
    if (a && !ev.target.closest("a, button")) location.hash = a.getAttribute("href");
  });
  el.querySelectorAll(".rv-sec-head").forEach(h => {
    h.onclick = () => {
      const body = h.nextElementSibling;
      const open = body.hidden;
      body.hidden = !open;
      h.setAttribute("aria-expanded", open ? "true" : "false");
      _rvSecState.set(h.dataset.sec, open);
    };
  });
  loadInboxPrStats(rows);
  // The 20s poll rebuilds innerHTML — restore the j/k cursor if it still fits.
  if (_rvFocus >= 0) {
    const trs = rvInboxRows();
    if (_rvFocus < trs.length) trs[_rvFocus].classList.add("row-focus");
    else _rvFocus = -1;
  }
}

/* j/k row cursor on the Reviews inbox (list view only, never the detail
   route or the raw feed). Enter opens the focused row's PR detail. */
function rvInboxActive() {
  return /^#\/reviews(\?|$)/.test(location.hash) &&
         !!document.getElementById("rv-inbox");
}
function rvInboxRows() {
  return [...document.querySelectorAll("#rv-inbox tbody tr")];
}
/* Focus can land inside a collapsed section — open it so the cursor stays visible. */
function rvRevealRow(row) {
  const body = row && row.closest(".rv-sec-body");
  if (!body || !body.hidden) return;
  body.hidden = false;
  const head = body.previousElementSibling;
  if (head) head.setAttribute("aria-expanded", "true");
  if (head && head.dataset.sec) _rvSecState.set(head.dataset.sec, true);
}
function rvMoveFocus(delta) {
  const rows = rvInboxRows();
  if (!rows.length) { _rvFocus = -1; return; }
  _rvFocus = delta > 0 ? Math.min(rows.length - 1, _rvFocus + 1)
                       : Math.max(-1, _rvFocus - 1);
  rows.forEach((r, i) => r.classList.toggle("row-focus", i === _rvFocus));
  if (_rvFocus >= 0) { rvRevealRow(rows[_rvFocus]); rows[_rvFocus].scrollIntoView({ block: "nearest" }); }
}
function rvOpenFocused() {
  const rows = rvInboxRows();
  if (_rvFocus < 0 || _rvFocus >= rows.length) return;
  const a = rows[_rvFocus].querySelector("a.rv-title, td a");
  const href = a && a.getAttribute("href");   // "#/reviews/<repo>/<pr>"
  if (href) location.hash = href;
}

async function renderReviews(params) {
  // Bare #/reviews restores the last-used filter; an explicit ?q= always wins.
  let q = params.get("q");
  if (q == null) {
    q = "";
    try { q = localStorage.getItem("rv_filter_q") || ""; } catch (e) { /* private mode */ }
  }
  const outcome = params.get("outcome") || "all";
  const repo = params.get("repo") || "";
  view.innerHTML = head(t("page.reviews"), t("page.reviews.note")) +
    `<div class="toolbar rv-toolbar">
      <input id="rv-filter" type="search" placeholder="${esc(t("rv.filter_ph"))}" value="${esc(q)}" aria-label="${esc(t("rv.filter_aria"))}">
      <div class="seg" id="rv-outcome" role="group" aria-label="${esc(t("rv.outcome"))}" title="${esc(t("rv.outcome"))}">
        ${["all", "success", "failure"].map(o =>
          `<button type="button" class="seg-btn${o === outcome ? " on" : ""}" data-o="${o}" aria-pressed="${o === outcome}">${esc(t("rv.outcome." + o))}</button>`).join("")}
      </div>
      <select id="rv-repo" class="rv-repo-pill" aria-label="${esc(t("rv.repo.filter"))}" title="${esc(t("rv.repo.filter"))}">
        <option value="">${esc(t("rv.repo.all"))}</option>
        ${repo ? `<option value="${esc(repo)}" selected>${esc(repo)}</option>` : ""}
      </select>
      <span class="t-meta" id="rv-counts"></span>
      <button class="btn btn-ghost btn-sm" id="rv-refresh">${t("btn.reload")}</button>
    </div>
    <div class="rv-sections">
      <div id="rv-inbox">${skel(4)}</div>
    </div>
    <details class="raw-feed"><summary>
      <span class="panel-title">${t("rv.raw")}</span>
      <span class="panel-note" id="rv-raw-note"></span>
    </summary><div id="rv-table">${skel(4)}</div></details>`;
  $("#rv-refresh").onclick = loadReviews;
  $("#rv-filter").oninput = debounce(() => {
    rvSyncHash();
    applyRvFilter();
    renderInbox(buildInbox($("#rv-filter").value));
  }, 300);
  $("#rv-outcome").onclick = (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b || b.classList.contains("on")) return;
    $("#rv-outcome").querySelectorAll(".seg-btn").forEach(x => {
      const on = x === b;
      x.classList.toggle("on", on);
      x.setAttribute("aria-pressed", String(on));
    });
    rvSyncHash();
    renderInbox(buildInbox($("#rv-filter").value));
  };
  $("#rv-repo").onchange = () => {
    rvSyncHash();
    renderInbox(buildInbox($("#rv-filter").value));
    applyRvFilter();
  };
  pollTimer = pollEvery(loadReviews, 20000);
  loadReviews();
}

async function loadReviews() {
  const pausedP = fetchPaused();
  let a = null;
  try { a = await api("/activity"); }
  catch (e) { a = null; }
  const runs = await fetchRuns("?limit=200&findings=summary");
  const paused = await pausedP;
  if (paused !== null) _rvPaused = paused;
  if (a === null) {
    setConn("err");
    _rvRuns = runs;
    if (Array.isArray(runs)) {
      // activity log unreachable but run history works — inbox still renders
      renderInbox(buildInbox(($("#rv-filter") || {}).value || ""));
      syncRepoSelect();
      const tel = $("#rv-table");
      if (tel && !tel.dataset.loaded) tel.innerHTML = errBox(t("err.api"));
    } else {
      ["rv-inbox", "rv-table"].forEach(id => {
        const el = document.getElementById(id);
        if (el && !el.dataset.loaded) el.innerHTML = errBox(t("err.api"));
      });
    }
    return;
  }
  _rvEvents = (Array.isArray(a.events) ? a.events : []).filter(e => e.repo || e.pr);
  _rvRuns = runs;
  setConn("ok");
  renderInbox(buildInbox(($("#rv-filter") || {}).value || ""));
  syncRepoSelect();
  applyRvFilter();
}

function rvEventRow(e) {
  const lv = lvlTitle(e.level);
  return `<tr>
    <td class="nowrap faint mono" style="font-size:11px">${esc(e.time ? e.time.slice(5, 19).replace("T", " ") : fmtClock(e.ts))}</td>
    <td><span class="lvl lvl-${e.level}"${lv ? ` title="${esc(lv)}"` : ""}>${e.level}</span></td>
    <td class="mono nowrap">${esc(e.repo || "—")}</td>
    <td class="mono" title="${esc(t("tip.pr_num"))}">${e.pr ? `<a href="${GH_PR_URL(e.repo, e.pr)}" target="_blank" rel="noopener">#${esc(e.pr)}</a>` : "—"}</td>
    <td class="dim">${esc(e.command || "—")}</td>
    <td class="dim" style="max-width:380px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
    <td class="nowrap">${e.repo && e.pr ? `<button class="btn btn-ghost btn-sm" title="${esc(t("tip.retrigger"))}" data-repo="${esc(e.repo)}" data-pr="${esc(e.pr)}">${t("btn.retrigger")}</button>` : ""}</td>
  </tr>`;
}

function applyRvFilter() {
  const rawQ = ($("#rv-filter")?.value || "");
  const quals = rvParseQuery(rawQ);
  const q = quals.needle;
  const repo = rvFilterOpts().repo;
  const lvl = quals.level.toUpperCase();
  const rows = _rvEvents.filter(e =>
    (!q || (e.repo + " " + e.pr + " " + e.message).toLowerCase().includes(q)) &&
    (!repo || sameRepo(e.repo, repo)) &&
    (!quals.repo || sameRepo(e.repo, quals.repo)) &&
    (!quals.pr || prNum(e.pr) === prNum(quals.pr)) &&
    (!lvl || String(e.level || "").toUpperCase() === lvl));
  const el = $("#rv-table"); if (!el) return;
  el.dataset.loaded = "1";
  const note = $("#rv-raw-note");
  if (note) note.textContent = t("rv.raw.note", { n: _rvEvents.length });
  const errs = _rvEvents.filter(e => e.level === "ERROR").length;
  const warns = _rvEvents.filter(e => e.level === "WARNING").length;
  const meta = $("#rv-counts");
  if (meta) meta.textContent = t("rv.counts", { shown: rows.length, errs, warns });
  if (!rows.length) { el.innerHTML = empty(rawQ || repo ? t("empty.rv_filter") : t("empty.rv_none")); return; }
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.when")}</th><th>${t("th.level")}</th><th>${t("th.repo")}</th><th>${t("th.pr")}</th><th>${t("th.command")}</th><th>${t("th.event")}</th><th></th>
    </tr></thead><tbody>${rows.slice(0, 80).map(rvEventRow).join("")}</tbody></table>`;
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = () => retrigger(b.dataset.repo, b.dataset.pr, b));
}
