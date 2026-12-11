/* feature/review-detail.js — split from app.js */
"use strict";

/* ---------- Review detail ---------- */
const _openFindings = new Set();  // survives the 20s detail re-poll
let _fndLineMap = new Map();      // file -> Set(line numbers with a finding)

function sevBadge(sev) {
  const s = String(sev || "").toUpperCase();
  const cls = /^P[0-3]$/.test(s) ? "sev-" + s.toLowerCase() : "sev-other";
  return `<span class="sev ${cls}">${esc(s || "?")}</span>`;
}

/* GitHub URL for a finding: blob at the reviewed head_sha when known,
   else the PR files page, else the repo tree. */
function ghFindingUrl(run, f) {
  const repo = run.repo;
  if (!repo) return "";
  const file = String(f.file || "").replace(/^\/+/, "");
  const path = file ? file.split("/").map(encodeURIComponent).join("/") : "";
  const sha = String(run.head_sha || "").trim();
  const ref = String(run.head_ref || "").trim();
  const refEnc = sha ? encodeURIComponent(sha) : encodeURI(ref);
  const frag = f.line
    ? "#L" + encodeURIComponent(f.line) +
      (f.end_line != null && String(f.end_line) !== String(f.line) ? "-L" + encodeURIComponent(f.end_line) : "")
    : "";
  if (path && (sha || ref))
    return `https://github.com/${encodeURIComponent(repo)}/blob/${refEnc}/${path}${frag}`;
  const pr = prNum(run.pr ?? run.pull_request ?? run.api_url ?? run.pr_number);
  if (pr) return `https://github.com/${encodeURIComponent(repo)}/pull/${encodeURIComponent(pr)}/files`;
  return path ? `https://github.com/${encodeURIComponent(repo)}/tree/HEAD/${path}` : "";
}

async function copyFinding(text, okKey = "fnd.copied") {
  try { await navigator.clipboard.writeText(text); toast(t(okKey)); return true; }
  catch (e) { /* non-secure context — fall through to execCommand */ }
  try {
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); ta.remove();
    toast(t(okKey)); return true;
  } catch (e2) { toast(t("fnd.copy_fail"), "err"); return false; }
}

function bindCopyButtons(rootEl) {
  rootEl.querySelectorAll("[data-copy-finding]").forEach(b =>
    b.onclick = async (e) => {
      e.preventDefault(); e.stopPropagation();
      if (await copyFinding(b.dataset.copyFinding))
        flashIcon(b.querySelector(".morph-ico path"), MORPH.copy);
    });
  rootEl.querySelectorAll("[data-copy-fix]").forEach(b =>
    b.onclick = async (e) => {
      e.preventDefault(); e.stopPropagation();
      if (await copyFinding(b.dataset.copyFix, "fnd.copied_prompt"))
        flashIcon(b.querySelector(".morph-ico path"), MORPH.prompt);
    });
}

/* Fuller LLM-ready prompt built from the rich fields newer runs emit. */
function fixPromptText(f) {
  if (!f || typeof f !== "object") return "";
  const body = [f.content, f.reasoning, f.suggestion]
    .map(x => String(x || "").trim()).filter(Boolean).join("\n\n");
  if (!body) return "";
  const file = String(f.file || "").replace(/^\/+/, "");
  const ln = [f.line, f.end_line].filter(v => v != null && v !== "").map(String);
  const head = [`File: ${file}`, ln.length ? `Lines: ${ln.join("-")}` : "", `Issue: ${f.title || ""}`]
    .filter(Boolean).join("\n");
  return head + "\n\n" + body;
}

/* copy · fix-prompt copy · GitHub link — shared by both finding rows. */
function findingButtons(run, f, loc) {
  const copyText = [loc, f.title].filter(Boolean).join(" ").trim();
  const ghUrl = ghFindingUrl(run, f);
  const fp = fixPromptText(f);
  return `${copyText ? `<button class="btn btn-ghost btn-sm fnd-act" data-copy-finding="${esc(copyText)}" title="${esc(t("fnd.copy"))}" aria-label="${esc(t("fnd.copy"))}">${morphSvg(MORPH.copy)}</button>` : ""}${fp ? `<button class="btn btn-ghost btn-sm fnd-act" data-copy-fix="${esc(fp)}" title="${esc(t("fnd.copy_prompt"))}" aria-label="${esc(t("fnd.copy_prompt"))}">${morphSvg(MORPH.prompt)}</button>` : ""}${ghUrl ? `<a class="btn btn-ghost btn-sm fnd-act" href="${esc(ghUrl)}" target="_blank" rel="noopener" title="${esc(t("fnd.open_file"))}" aria-label="${esc(t("fnd.open_file"))}">↗</a>` : ""}`;
}

function findingItem(r, f) {
  const lineTxt = f.line != null && f.line !== ""
    ? String(f.line) + (f.end_line != null && String(f.end_line) !== String(f.line) ? "-" + f.end_line : "")
    : null;
  const loc = [f.file, lineTxt].filter(x => x != null && x !== "").join(":");
  return `<li>${sevBadge(f.severity)}<span class="fnd-title" title="${esc(f.title || "")}">${esc(f.title || "—")}</span>${loc ? `<span class="fnd-loc">${esc(loc)}</span>` : ""}${findingButtons(r, f, loc)}</li>`;
}

function findingsDetailRow(r) {
  if (!Array.isArray(r.findings)) return "";
  const items = r.findings;
  // Old records have no findings key at all; completed runs with an empty
  // list still get the row so "no findings" is explicit rather than absent.
  if (!items.length && runStatus(r) !== "done") return "";
  const key = [r.repo || "", r.pr || "", r.ts || "", r.model || ""].join("|");
  const body = items.length
    ? `<ul class="findings-list">${items.map(f => findingItem(r, f)).join("")}</ul>`
    : `<div class="faint" style="padding:6px 0">${esc(t("rv.fnd.none"))}</div>`;
  return `<tr class="fnd-row"><td colspan="8"><details class="fnd" data-key="${esc(key)}">
    <summary><span class="fnd-sum">${t("th.findings")}</span> <span class="faint mono">${items.length}</span></summary>
    <div class="fnd-body">${body}</div></details></td></tr>`;
}

function renderRunRow(r) {
  const st = runStatus(r);
  const f = runFindings(r);
  const ts = runTs(r);
  const sc = typeof r.score === "number" ? r.score : parseFloat(r.score);
  const scoreHtml = Number.isFinite(sc)
    ? `<span class="score ${sc >= 4 ? "ok" : sc >= 3 ? "mid" : "bad"}" title="${esc(t("tip.score"))}">${sc.toFixed(1)}</span>`
    : '<span class="faint">—</span>';
  return `<tr>
    <td class="nowrap faint mono" style="font-size:11px">${ts ? esc(fmtClock(ts)) : "—"}</td>
    <td><span class="st ${stClass(st)}" title="${esc(t("tip.run_outcome"))}">${esc(stLabel(st))}</span></td>
    <td>${scoreHtml}</td>
    <td>${findingsCell(f, null)}</td>
    <td class="dim nowrap" title="${esc(t("th.duration"))}">${fmtDur(r.duration_s)}</td>
    <td class="mono dim" title="${esc(t("tip.run_model"))}">${esc(r.model || "—")}</td>
    <td class="dim">${esc(r.trigger || "—")}</td>
    <td class="dim" style="max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"${r.error ? ` title="${esc(r.error)}"` : ""}>${esc(r.error || "—")}</td>
  </tr>` + findingsDetailRow(r);
}

async function renderReviewDetail(repo, pr) {
  view.innerHTML = head(`${esc(repo)} <span class="faint mono">#${esc(pr)}</span>`, t("rv.detail.note")) +
    `<div id="rvd-head">${skel(2)}</div>
    <div class="rvd-cols">
      <div class="rvd-frail">
        <aside class="panel rvd-rail" aria-label="${esc(t("rv.findings.title"))}">
          <div class="panel-head">
            <span class="panel-title">${t("rv.findings.title")}</span>
            <span class="panel-note" id="rvd-fnd-note"></span>
            <span class="panel-actions"><span id="rvd-fnd-p0"></span><button type="button" class="btn btn-ghost btn-sm rvd-jump" id="rvd-jump">↓ ${t("rv.files.title")}</button></span>
          </div>
          <div id="rvd-findings" class="rvd-rail-body">${skel(4)}</div>
        </aside>
        <div id="rvd-triage"></div>
      </div>
      <section class="panel rvd-diff">
        <div class="panel-head">
          <span class="panel-title">${t("rv.files.title")}</span>
          <span class="panel-note" id="rvd-files-note"></span>
          <span class="panel-actions">
            <button class="btn btn-ghost btn-sm" id="rvd-files-expand" title="${esc(t("tip.files_expand"))}">${t("rv.files.expand_all")}</button>
            <button class="btn btn-ghost btn-sm" id="rvd-files-collapse" title="${esc(t("tip.files_collapse"))}">${t("rv.files.collapse_all")}</button>
          </span>
        </div>
        <div id="rvd-files">${skel(4)}</div>
      </section>
    </div>
    <div id="rvd-artifact"></div>
    <details class="raw-feed rvd-history"><summary>
      <span class="panel-title">${t("rv.hist.title")}</span>
      <span class="panel-note" id="rvd-hist-note"></span>
    </summary>
    <div class="rvd-hist-body">
      <div class="panel"><div class="panel-head">
        <span class="panel-title">${t("rv.runs")}</span>
        <span class="panel-note" id="rvd-run-note"></span>
      </div><div id="rvd-runs">${skel(3)}</div></div>
      <div class="panel"><div class="panel-head">
        <span class="panel-title">${t("rv.timeline")}</span>
        <span class="panel-note" id="rvd-ev-note"></span>
      </div><div id="rvd-events">${skel(4)}</div></div>
    </div></details>`;
  $("#rvd-jump").onclick = () => {
    const target = document.getElementById("rvd-files");
    if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const eachFileRow = (fn) => document.querySelectorAll("#rvd-files .diff-file").forEach((row) => {
    const body = row.querySelector(".diff-body");
    if (body && fn(body.hidden)) row.querySelector(".diff-file-head").click();
  });
  $("#rvd-files-expand").onclick = () => eachFileRow((hidden) => hidden);
  $("#rvd-files-collapse").onclick = () => eachFileRow((hidden) => !hidden);
  pollTimer = pollEvery(() => loadReviewDetail(repo, pr), 20000);
  loadReviewDetail(repo, pr);
}

/* ---------- PR detail: header / findings / diff ---------- */

/* Secondary topbar + header card, both re-rendered into #rvd-head on every poll.
   Open on GitHub is the single primary action of this screen. */
function rvdTopbarHtml(repo, pr) {
  return `<div class="rvd-top">
    <a class="btn btn-ghost btn-sm" href="#/reviews">← ${t("rv.back")}</a>
    ${crumbs([[t("page.reviews"), "#/reviews"]], `${repo} #${pr}`)}
    <span class="rvd-top-actions">
      <button class="btn btn-ghost btn-sm" id="rvd-refresh" title="${esc(t("btn.reload"))}" aria-label="${esc(t("btn.reload"))}">↻</button>
      <button class="btn btn-ghost" id="rvd-retrigger" title="${esc(t("tip.retrigger"))}">${t("btn.retrigger")}</button>
      <a class="btn btn-primary" href="${GH_PR_URL(repo, pr)}" target="_blank" rel="noopener">↗ ${t("rv.open_gh")}</a>
    </span>
  </div>`;
}

function bindRvdTop(host, repo, pr) {
  const r = host.querySelector("#rvd-refresh"), g = host.querySelector("#rvd-retrigger");
  if (r) r.onclick = () => loadReviewDetail(repo, pr);
  if (g) g.onclick = (e) => retrigger(repo, pr, e.currentTarget);
}

function renderPrHead(prd, repo, pr, score, authorFb, verdict) {
  const el = $("#rvd-head");
  if (!el) return;
  const meta = prd && prd.meta && typeof prd.meta === "object" ? prd.meta : null;
  const verdictHtml = verdict ? verdictChipHtml(verdict) : "";
  const scoreChip = score == null ? "" :
    `<span class="pr-score" title="${esc(t("tip.score"))}">${score.toFixed(1)}<span class="faint">/5</span></span>`;
  if (!meta) {
    const segs = [`<span class="faint">${esc(t("rv.pr.meta_err"))}</span>`];
    if (authorFb)
      segs.push(`<span><span class="faint">${esc(t("rv.pr.author"))}</span> <b>${esc(authorFb)}</b></span>`);
    el.innerHTML = rvdTopbarHtml(repo, pr) + `<section class="rvd-head-card"><div class="rvd-head-main">
      <div class="rvd-title mono">${esc(repo)} <span class="faint">#${esc(pr)}</span></div>
      <div class="rvd-meta">${verdictHtml}${scoreChip}${segs.join(`<span class="rv-dot">·</span>`)}${pausedBadge(repo, pr)}</div>
    </div></section>`;
    bindRvdTop(el, repo, pr);
    return;
  }
  const state = String(meta.state || "").toLowerCase();
  const stKey = { open: "rv.state.open", merged: "rv.state.merged", closed: "rv.state.closed" }[state] || "rv.state.other";
  const stCls = state === "open" ? "st-run" : state === "merged" ? "st-info"
    : state === "closed" ? "st-err" : "st-idle";
  const seg = [];
  const user = (meta.user && typeof meta.user === "object" ? (meta.user.login || meta.user.name || "") : meta.user) || authorFb || "";
  if (user) seg.push(`<span><span class="faint">${esc(t("rv.pr.author"))}</span> <b>${esc(user)}</b></span>`);
  const refs = [meta.base_ref, meta.head_ref].filter(Boolean).map(String);
  if (refs.length)
    seg.push(`<span class="pr-refs" title="${esc(t("rv.pr.base"))} → ${esc(t("rv.pr.head"))}">${esc(refs.join(" → "))}</span>`);
  if (meta.additions != null || meta.deletions != null)
    seg.push(`<span class="diff-nums"><span class="pr-add">+${fmtNum(meta.additions)}</span> <span class="pr-del">−${fmtNum(meta.deletions)}</span></span>`);
  if (meta.changed_files != null)
    seg.push(`<span>${fmtNum(meta.changed_files)} ${esc(t("rv.stat.files"))}</span>`);
  el.innerHTML = rvdTopbarHtml(repo, pr) + `<section class="rvd-head-card"><div class="rvd-head-main">
    <div class="rvd-head-row">
      <h2 class="rvd-title">${esc(meta.title || `${repo} #${pr}`)}</h2>
      <span class="st ${stCls}">${esc(t(stKey))}</span>
    </div>
    <div class="rvd-meta">${verdictHtml}${scoreChip}${seg.join(`<span class="rv-dot">·</span>`)}${pausedBadge(repo, pr)}</div>
  </div></section>`;
  bindRvdTop(el, repo, pr);
}

/* Rich finding row for the top panel: expandable details with the
   content / reasoning / suggestion fields newer runs emit. */
function fndRichItem(f, run, i) {
  const lineTxt = f.line != null && f.line !== ""
    ? "L" + f.line + (f.end_line != null && String(f.end_line) !== String(f.line) ? "-L" + f.end_line : "")
    : null;
  const loc = [f.file, lineTxt].filter(x => x != null && x !== "").join(":");
  const acts = findingButtons(run, f, loc);
  let confHtml = "";
  if (f.confidence != null && f.confidence !== "") {
    const cn = typeof f.confidence === "string" && f.confidence.trim().endsWith("%")
      ? parseFloat(f.confidence) : Number(f.confidence);
    if (Number.isFinite(cn))
      confHtml = `<span class="fnd-conf mono" title="${esc(t("fnd.confidence"))}">${esc(fmtPct(cn))}</span>`;
  }
  const title = `<span class="fnd-title" title="${esc(f.title || "")}">${esc(f.title || "—")}</span>`;
  const locHtml = loc ? `<span class="fnd-loc">${esc(loc)}</span>` : "";
  const secs = [
    f.content ? `<div class="fndx-sec"><div class="fndx-lbl">${t("fnd.details")}</div><div class="fndx-txt">${esc(f.content)}</div></div>` : "",
    f.reasoning ? `<div class="fndx-sec"><div class="fndx-lbl">${t("fnd.reasoning")}</div><div class="fndx-txt">${esc(f.reasoning)}</div></div>` : "",
    f.suggestion ? `<div class="fndx-sec fndx-sugg"><div class="fndx-lbl">${t("fnd.suggestion")}</div><div class="fndx-txt">${esc(f.suggestion)}</div></div>` : "",
  ].join("");
  if (!secs)
    return `<li>${sevBadge(f.severity)}${title}${confHtml}${locHtml}${acts}</li>`;
  const key = "prf|" + i;
  return `<li class="fndx-li"><details class="fndx"${_openFindings.has(key) ? " open" : ""} data-key="${esc(key)}">
    <summary>${sevBadge(f.severity)}${title}${confHtml}${locHtml}${acts}</summary>
    <div class="fndx-body">${secs}</div></details></li>`;
}

function bindFndDetails(root) {
  root.querySelectorAll("details.fnd, details.fndx").forEach(d => {
    const key = d.dataset.key;
    if (!key) return;
    if (_openFindings.has(key)) d.open = true;
    d.addEventListener("toggle", () => {
      if (d.open) _openFindings.add(key); else _openFindings.delete(key);
    });
  });
}

/* Top "Findings" panel: the /pr endpoint's findings are authoritative
   (latest successful run); fall back to the newest done run's findings
   when the endpoint is absent. */
function renderPrFindings(prd, sorted, repo, pr) {
  const el = $("#rvd-findings"), note = $("#rvd-fnd-note");
  if (!el) return;
  const doneRuns = (sorted || []).filter(r => runStatus(r) === "done");
  const srcRun = doneRuns[0] || null;
  let list = null, listRun = null;
  if (prd && Array.isArray(prd.findings)) {
    list = prd.findings;
    listRun = { repo, pr: prNum(pr), head_sha: prd.meta && prd.meta.head_sha,
                head_ref: prd.meta && prd.meta.head_ref };
  } else if (srcRun) {
    const run = doneRuns.find(r => Array.isArray(r.findings)) || srcRun;
    list = Array.isArray(run.findings) ? run.findings : [];
    listRun = run;
  }
  if (list === null) {
    if (note) note.textContent = "";
    _fndLineMap = new Map();
    el.innerHTML = empty(t("rv.findings.pending"));
    return;
  }
  const sevOrd = f => {
    const m = String(f.severity || "").toUpperCase();
    return /^P[0-3]$/.test(m) ? +m[1] : 9;
  };
  const items = list.slice().sort((x, y) =>
    sevOrd(x) - sevOrd(y) ||
    String(x.file || "").localeCompare(String(y.file || "")) ||
    (Number(x.line) || 0) - (Number(y.line) || 0));
  if (note) {
    const meta = [t("rv.findings.latest")];
    if (srcRun) {
      if (srcRun.model) meta.push(srcRun.model);
      const d = fmtDur(srcRun.duration_s);
      if (d !== "—") meta.push(d);
      const ts = runTs(srcRun);
      if (ts) meta.push(fmtClock(ts));
    }
    meta.push(t("rv.findings.count", { n: items.length }));
    note.textContent = meta.join(" · ");
  }
  const p0Host = $("#rvd-fnd-p0");
  if (p0Host) {
    const p0n = items.filter(f => String(f.severity || "").toUpperCase() === "P0").length;
    p0Host.innerHTML = p0n ? sevBadge("P0").replace(/>P0</, `>P0 ${p0n}<`) : "";
  }
  // Diff gutter markers read this map: file -> set of new-side line numbers.
  _fndLineMap = new Map();
  for (const f of items) {
    const file = String(f.file || "");
    const ln = Number(f.line);
    if (!file || !Number.isFinite(ln)) continue;
    if (!_fndLineMap.has(file)) _fndLineMap.set(file, new Set());
    _fndLineMap.get(file).add(ln);
  }
  if (!items.length) {
    el.innerHTML = `<div class="empty"><span class="st st-run" style="margin-right:6px">✓</span>${esc(t("rv.findings.clean"))}</div>`;
    return;
  }
  el.innerHTML = `<ul class="findings-list">${items.map((f, i) => fndRichItem(f, listRun, i)).join("")}</ul>`;
  bindFndDetails(el);
  bindCopyButtons(el);
  el.querySelectorAll(".fndx summary a.fnd-act").forEach(a =>
    a.onclick = (e) => { e.preventDefault(); e.stopPropagation(); window.open(a.href, "_blank", "noopener"); });
}
