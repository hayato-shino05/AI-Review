/* feature/artifact.js — split from app.js */
"use strict";

/* ---------- Review artifact ---------- */

const ART_CTX = 4;
const _openArtFiles = new Set();
const _artRunSel = {};  // repo|pr -> run key of the artifact run the user picked
let _artJsonPayload = null;  // JSON-serializable artifact of the last render

function artRunKey(r) {
  return String(runTs(r)) + "|" + String(r && r.head_sha || "");
}

function artifactShaEq(a, b) {
  a = String(a || "").toLowerCase(); b = String(b || "").toLowerCase();
  if (!a || !b) return true;
  const n = Math.min(a.length, b.length, 12);
  return a.slice(0, n) === b.slice(0, n);
}

function artifactVerdict(score, p0) {
  if (typeof score !== "number" || !Number.isFinite(score)) return null;
  if (p0 > 0 || score < 1.5) return "request_changes";
  if (score < 3.0) return "changes_suggested";
  if (score < 4.25) return "approve_comments";
  return "approve";
}

/* Verdict for a single run record — prefers the verdict stored by the
   backend at record time, else derives it from score + p0_count. */
function runVerdict(run) {
  if (!run || runStatus(run) !== "done") return null;
  const stored = String(run.verdict || "");
  const score = typeof run.score === "number" ? run.score : parseFloat(run.score);
  if (!["approve", "approve_comments", "changes_suggested", "request_changes"].includes(stored) &&
      !Number.isFinite(score)) return null;
  const p0 = parseFloat(run.p0_count) || 0;
  const key = ["approve", "approve_comments", "changes_suggested", "request_changes"].includes(stored)
    ? stored : artifactVerdict(score, p0);
  return { key, score: Number.isFinite(score) ? score : null };
}

function verdictChipHtml(v) {
  if (!v || !v.key) return "";
  const scoreTip = v.score != null ? `: ${v.score.toFixed(1)}/5` : "";
  const tone = v.key === "approve" || v.key === "approve_comments" ? " ok"
    : v.key === "request_changes" ? " req"
    : v.key === "changes_suggested" ? " warn" : "";
  return `<span class="vchip${tone}" title="${esc(t("tip.score"))}${scoreTip}">${esc(t("art.verdict." + v.key))}</span>`;
}

/* Latest verdict per repo+pr from a runs list (newest first in, newest kept). */
function latestVerdicts(runs, cap) {
  const seen = new Set(), out = [];
  const sorted = (runs || []).slice().sort((a, b) => runTs(b) - runTs(a));
  for (const r of sorted) {
    const v = runVerdict(r);
    if (!v) continue;
    const repo = String(r.repo || ""), pr = prNum(r.pr ?? r.pull_request ?? r.pr_number ?? r.api_url);
    const k = repo + "|" + pr;
    if (!repo || !pr || seen.has(k)) continue;
    seen.add(k);
    out.push({ repo, pr, v, ts: runTs(r) });
    if (out.length >= (cap || 8)) break;
  }
  return out;
}

/* Anchor a finding to its file's patch: returns diff rows around the
   finding's new-side line, or null when it cannot be located. */
function artifactEvidence(f, files) {
  const fname = String((f && f.file) || "");
  const ln = Number(f && f.line);
  if (!fname || !Number.isFinite(ln)) return null;
  const file = (files || []).find(x => String(x.filename || "") === fname);
  if (!file || !file.patch) return null;
  const rows = parsePatchRows(file.patch);
  let idx = -1;
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if ((r.t === "a" || r.t === "c") && r.new === ln) { idx = i; break; }
  }
  if (idx < 0) return null;
  return rows.slice(Math.max(0, idx - ART_CTX), Math.min(rows.length, idx + ART_CTX + 1))
    .filter(r => r.t !== "m");
}

function artFindingItem(f, run, i, evRows) {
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
  const unanchored = !evRows ? `<span class="art-unanchored" title="${esc(t("art.unver"))}">?</span>` : "";
  const title = `<span class="fnd-title" title="${esc(f.title || "")}">${esc(f.title || "—")}</span>`;
  const locHtml = loc ? `<span class="fnd-loc">${esc(loc)}</span>` : "";
  const evHtml = evRows
    ? `<div class="fndx-sec"><div class="fndx-lbl">${t("art.evidence")}</div><div class="art-ev"><div class="diff-lines">${evRows.map(diffLineHtml).join("")}</div></div></div>`
    : "";
  const secs = [
    evHtml,
    f.content ? `<div class="fndx-sec"><div class="fndx-lbl">${t("fnd.details")}</div><div class="fndx-txt">${esc(f.content)}</div></div>` : "",
    f.reasoning ? `<div class="fndx-sec"><div class="fndx-lbl">${t("fnd.reasoning")}</div><div class="fndx-txt">${esc(f.reasoning)}</div></div>` : "",
    f.suggestion ? `<div class="fndx-sec fndx-sugg"><div class="fndx-lbl">${t("fnd.suggestion")}</div><div class="fndx-txt">${esc(f.suggestion)}</div></div>` : "",
  ].join("");
  if (!secs)
    return `<li>${sevBadge(f.severity)}${unanchored}${title}${confHtml}${locHtml}${acts}</li>`;
  const key = "artf|" + (f.finding_id || `${f.file}:${f.line}:${i}`);
  return `<li class="fndx-li"><details class="fndx"${_openFindings.has(key) ? " open" : ""} data-key="${esc(key)}">
    <summary>${sevBadge(f.severity)}${unanchored}${title}${confHtml}${locHtml}${acts}</summary>
    <div class="fndx-body">${secs}</div></details></li>`;
}

/* "Review artifact" panel: verdict + score + findings grouped by file with
   diff-anchored evidence. Fed entirely by the /pr payload + run list — no
   extra fetches. */
function renderPrArtifact(prd, sorted, repo, pr) {
  const host = $("#rvd-artifact");
  if (!host) return;
  if (!prd || !Array.isArray(prd.findings)) { host.innerHTML = ""; return; }
  const doneRuns = (sorted || []).filter(r => runStatus(r) === "done");
  const newestAny = (sorted || [])[0] || null;
  const selKey = repo + "|" + pr;
  const picked = _artRunSel[selKey];
  const artifactRun = (picked && doneRuns.find(r => artRunKey(r) === picked)) || doneRuns[0] || null;
  const isLatest = !artifactRun || artifactRun === doneRuns[0];
  const meta = prd.meta && typeof prd.meta === "object" ? prd.meta : null;
  /* Findings/score: the /pr payload reflects the newest successful run; an
     older selected run falls back to its own recorded finding details. */
  const srcFindings = isLatest ? prd.findings
    : (artifactRun && Array.isArray(artifactRun.findings) ? artifactRun.findings : []);
  const score = isLatest
    ? (typeof prd.score === "number" && Number.isFinite(prd.score) ? prd.score : null)
    : (artifactRun ? (typeof artifactRun.score === "number" ? artifactRun.score : parseFloat(artifactRun.score)) : null);
  const scoreOk = score != null && Number.isFinite(score) ? score : null;
  const items = (Array.isArray(srcFindings) ? srcFindings : []).slice().sort((x, y) => {
    const so = f => { const m = String(f.severity || "").toUpperCase(); return /^P[0-3]$/.test(m) ? +m[1] : 9; };
    return so(x) - so(y) || String(x.file || "").localeCompare(String(y.file || "")) ||
      (Number(x.line) || 0) - (Number(y.line) || 0);
  });
  const files = Array.isArray(prd.files) ? prd.files : [];
  const evMap = new Map();
  const unver = [];
  items.forEach((f, i) => {
    const rows = artifactEvidence(f, files);
    evMap.set(i, rows);
    if (!rows) unver.push(f);
  });
  const p0 = artifactRun && Number.isFinite(+artifactRun.p0_count) ? +artifactRun.p0_count
    : items.filter(f => String(f.severity || "").toUpperCase() === "P0").length;
  const verdict = artifactRun ? artifactVerdict(scoreOk, p0) : null;
  const verdictKey = verdict ? `art.verdict.${verdict}` : "art.verdict.none";

  /* ---- head / meta line ---- */
  const metaBits = [];
  if (artifactRun) {
    if (artifactRun.model) metaBits.push(esc(artifactRun.model));
    const d = fmtDur(artifactRun.duration_s); if (d !== "—") metaBits.push(esc(d));
    const ts = runTs(artifactRun); if (ts) metaBits.push(esc(fmtClock(ts)));
    if (artifactRun.head_sha) metaBits.push(`<span class="mono faint" title="head sha">${esc(String(artifactRun.head_sha).slice(0, 7))}</span>`);
    const ratings = artifactRun.ratings && typeof artifactRun.ratings === "object" ? artifactRun.ratings : null;
    if (ratings) {
      const r = q => String(ratings[q] || "").toUpperCase();
      if (r("security") || r("reliability") || r("maintainability")) {
        metaBits.push(`<span class="faint" title="${esc(t("art.ratings", { s: r("security") || "—", r: r("reliability") || "—", m: r("maintainability") || "—" }))}">Q ${esc([r("security"), r("reliability"), r("maintainability")].filter(Boolean).join("/"))}</span>`);
      }
    }
  }
  const staleInfo = prd.stale && typeof prd.stale === "object" ? prd.stale : null;
  /* File-scoped staleness is only computed for the newest run; an older
     selected run falls back to a plain head-sha comparison. */
  const staleLegacy = !("stale" in prd) && artifactRun && meta && meta.head_sha &&
    !artifactShaEq(artifactRun.head_sha, meta.head_sha);
  const outdated = isLatest
    ? (staleInfo ? staleInfo.scope !== "none" : !!staleLegacy)
    : !!(artifactRun && meta && meta.head_sha && !artifactShaEq(artifactRun.head_sha, meta.head_sha));
  const movedClean = !!(isLatest && staleInfo && staleInfo.scope === "none");
  const gateStatus = artifactRun ? String(artifactRun.gate_status || "") : "";
  const gateBadge = gateStatus === "passed"
    ? `<span class="art-badge art-gate-pass">${esc(t("art.gate.passed"))}</span>`
    : gateStatus === "failed"
      ? `<span class="art-badge art-gate-fail" title="${esc(String(artifactRun.gate_failed_count || 0))}">${esc(t("art.gate.failed"))}</span>`
      : gateStatus === "skipped"
        ? `<span class="art-badge">${esc(t("art.gate.skipped"))}</span>`
        : "";

  /* ---- run selector + JSON export (panel head) ---- */
  let headExtra = "";
  if (doneRuns.length > 1) {
    const opts = doneRuns.slice(0, 12).map(r => {
      const ts = runTs(r);
      const label = `${ts ? fmtClock(ts) : "?"} · ${String(r.head_sha || "").slice(0, 7) || "—"} · ${r.model || ""}`.trim();
      return `<option value="${esc(artRunKey(r))}"${artRunKey(r) === artRunKey(artifactRun) ? " selected" : ""}>${esc(label)}</option>`;
    }).join("");
    headExtra += `<select id="art-run-sel" class="art-sel" title="${esc(t("art.pick_run"))}">${opts}</select>`;
  }
  headExtra += `<button class="btn btn-ghost btn-sm" id="art-json" title="${esc(t("art.export_json"))}">${esc(t("art.export_json"))}</button>`;

  /* ---- verdict block ---- */
  let verdictHtml;
  if (!artifactRun && newestAny) {
    verdictHtml = `<div class="art-verdict">${esc(t("art.failed"))}</div>
      <div class="art-sum faint">${esc(t("art.failed.note"))}</div>`;
  } else if (!artifactRun) {
    verdictHtml = `<div class="art-verdict faint">${esc(t("art.no_run"))}</div>`;
  } else {
    const scoreHtml = scoreOk != null
      ? `<span class="art-score">${esc(scoreOk.toFixed(1))}<span class="faint">/5</span></span>` : "";
    const sum = items.length
      ? esc(t("art.findings", { n: items.length, f: new Set(items.map(f => f.file).filter(Boolean)).size }))
      : esc(t("art.clean"));
    verdictHtml = `<div class="art-head">
        ${scoreHtml}
        <div style="min-width:0">
          <div class="art-verdict${verdict === "request_changes" ? " v-req" : ""}">${esc(t(verdictKey))}</div>
          <div class="art-sum">${sum}</div>
          ${metaBits.length ? `<div class="art-meta">${metaBits.join('<span class="faint">·</span>')}</div>` : ""}
        </div>
        ${outdated ? `<span class="art-badge">${esc(t("art.outdated"))}</span>` : ""}
        ${gateBadge}
      </div>
      ${outdated && artifactRun && meta && meta.head_sha ? `<div class="art-outdated-note faint">${esc(t("art.outdated.note", { sha: String(artifactRun.head_sha).slice(0, 7), head: String(meta.head_sha).slice(0, 7) }))}</div>` : ""}
      ${movedClean ? `<div class="art-outdated-note art-moved faint">${esc(t("art.moved"))}</div>` : ""}`;
  }

  /* ---- findings grouped by file ---- */
  let findingsHtml = "";
  const groupFiles = [];
  if (artifactRun) {
    if (!items.length) {
      findingsHtml = `<div class="art-clean faint" style="padding:6px 16px 14px">${esc(t("art.clean"))}</div>`;
    } else {
      const groups = new Map();
      items.forEach((f, i) => {
        const k = String(f.file || "");
        if (!groups.has(k)) groups.set(k, []);
        groups.get(k).push([f, i]);
      });
      findingsHtml = [...groups.entries()].map(([file, fs]) => {
        groupFiles.push(file);
        const dir = file.includes("/") ? file.slice(0, file.lastIndexOf("/") + 1) : "";
        const base = file.split("/").pop() || file || "—";
        const open = _openArtFiles.has(file);
        const worst = fs.reduce((a, b) => {
          const sa = String(a[0].severity || "").toUpperCase(), sb = String(b[0].severity || "").toUpperCase();
          const ra = /^P[0-3]$/.test(sa) ? +sa[1] : 9, rb = /^P[0-3]$/.test(sb) ? +sb[1] : 9;
          return ra < rb ? a : b;
        }, fs[0])[0];
        return `<div class="art-file${open ? " open" : ""}">
          <div class="art-file-head" role="button" tabindex="0">
            <span class="chev">${open ? "▾" : "▸"}</span>
            <span class="art-fname"><span class="faint">${esc(dir)}</span><b>${esc(base)}</b></span>
            ${sevBadge(worst && worst.severity)}
            <span class="faint" style="margin-left:auto">${fs.length}</span>
          </div>
          <ul class="findings-list art-finds">${fs.map(([f, i]) => artFindingItem(f, artifactRun, i, evMap.get(i))).join("")}</ul>
        </div>`;
      }).join("");
    }
  }

  const unverHtml = unver.length ? `<div class="art-unver">
      <div class="fndx-lbl" style="margin-bottom:4px">${esc(t("art.unver"))} · ${unver.length}</div>
      <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("art.unver.note", { n: unver.length }))}</div>
      ${unver.map(f => `<div class="art-unver-it">${sevBadge(f.severity)}<span class="fnd-title">${esc(f.title || "—")}</span>${f.file ? `<span class="fnd-loc">${esc(f.file)}${f.line ? ":" + f.line : ""}</span>` : ""}</div>`).join("")}
    </div>` : "";

  _artJsonPayload = artifactRun ? {
    repo, pr: prNum(pr),
    run: {
      ts: artifactRun.ts || null, model: artifactRun.model || "",
      head_sha: artifactRun.head_sha || "", score: scoreOk,
      verdict: verdict || null, duration_s: artifactRun.duration_s ?? null,
      gate_status: artifactRun.gate_status || null,
      gate_failed_count: artifactRun.gate_failed_count ?? null,
      ratings: artifactRun.ratings || null,
    },
    stale: staleInfo || (outdated ? { scope: "unknown" } : { scope: "none" }),
    findings: items,
    unverifiable: unver,
  } : null;

  host.innerHTML = `<div class="panel"><div class="panel-head">
      <span class="panel-title">${esc(t("art.title"))}</span>
      <span class="panel-note">${esc(t("art.note"))}</span>
      <span class="panel-actions">${headExtra}</span>
    </div>${verdictHtml}${findingsHtml}${unverHtml}</div>`;

  const sel = $("#art-run-sel");
  if (sel) sel.onchange = () => {
    _artRunSel[selKey] = sel.value;
    renderPrArtifact(prd, sorted, repo, pr);
  };
  const jsonBtn = $("#art-json");
  if (jsonBtn) jsonBtn.onclick = () => exportArtifactJson();

  host.querySelectorAll(".art-file-head").forEach((h, gi) => {
    const file = groupFiles[gi];
    const tgl = () => {
      const open = h.parentElement.classList.toggle("open");
      h.querySelector(".chev").textContent = open ? "▾" : "▸";
      if (open) _openArtFiles.add(file); else _openArtFiles.delete(file);
    };
    h.onclick = tgl;
    h.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); tgl(); } };
  });
  bindFndDetails(host);
  bindCopyButtons(host);
}

async function exportArtifactJson() {
  if (!_artJsonPayload) { toast(t("art.no_run"), "err"); return; }
  try {
    await navigator.clipboard.writeText(JSON.stringify(_artJsonPayload, null, 2));
    toast(t("art.copied_json"));
  } catch {
    toast(t("fnd.copy_fail"), "err");
  }
}

/* "Static analysis" panel: triage items from the newest run that emitted
   any. Injected between Findings and Files changed; empty when absent. */
function renderPrTriage(sorted) {
  const host = $("#rvd-triage"); if (!host) return;
  const run = (sorted || []).find(r => r && r.triage &&
    Array.isArray(r.triage.items) && r.triage.items.length);
  if (!run) { host.innerHTML = ""; return; }
  const tri = run.triage;
  const items = tri.items.slice(0, 10);
  const total = Math.max(Number.isFinite(+tri.count) ? +tri.count : 0, tri.items.length);
  const more = Math.max(0, total - items.length);
  host.innerHTML = panel(t("rv.triage.title"), t("rv.triage.note", { n: total }),
    `<ul class="findings-list">${items.map(it => `<li>${sevBadge(it && it.severity)}<span class="fnd-title" title="${esc((it && it.title) || "")}">${esc((it && it.title) || "—")}</span>${it && it.file ? `<span class="fnd-loc">${esc(it.file)}</span>` : ""}</li>`).join("")}</ul>` +
    (more ? `<div class="faint" style="padding:6px 0;font-size:12px">${esc(t("rv.triage.more", { n: more }))}</div>` : ""));
}
