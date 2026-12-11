/* feature/diff.js — split from app.js */
"use strict";

/* ---------- Diff browser ---------- */

const _openDiffFiles = new Set();  // repo|pr|filename — survives the 20s re-poll
const _prPatchCache = new Map();   // "repo|pr" -> Promise<Map<filename, patch> | null>

// The initial /pr fetch uses ?patches=summary (no patch text). The first file
// expand lazy-fetches the full payload once; the cached promise makes every
// later expand — including after re-polls — resolve instantly.
function ensurePrPatches(repo, pr) {
  const key = repo + "|" + pr;
  let p = _prPatchCache.get(key);
  if (!p) {
    p = api(`/pr?repo=${encodeURIComponent(repo)}&pr=${encodeURIComponent(pr)}`)
      .then(prd => {
        const m = new Map();
        const files = prd && Array.isArray(prd.files) ? prd.files : [];
        for (const f of files) {
          if (f && f.filename != null && typeof f.patch === "string") m.set(f.filename, f.patch);
        }
        return m;
      })
      .catch(() => null);
    _prPatchCache.set(key, p);
  }
  return p;
}

function parsePatchRows(patch) {
  const rows = [];
  let oldNo = 0, newNo = 0, seenHunk = false;
  for (const raw of String(patch || "").split("\n")) {
    if (raw.startsWith("@@")) {
      const m = raw.match(/@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      oldNo = m ? +m[1] : 0;
      newNo = m ? +m[2] : 0;
      seenHunk = true;
      // GitHub-style: keep the @@ range plus the trailing section context
      const sec = raw.split("@@").slice(2).join("@@").trim();
      rows.push({ t: "h", text: raw, sec });
    } else if (!seenHunk) {
      rows.push({ t: "m", text: raw });
    } else if (raw[0] === "+") {
      rows.push({ t: "a", old: "", new: newNo++, text: raw.slice(1) });
    } else if (raw[0] === "-") {
      rows.push({ t: "d", old: oldNo++, new: "", text: raw.slice(1) });
    } else if (raw[0] === "\\") {
      rows.push({ t: "x", text: raw.slice(1) });
    } else {
      rows.push({ t: "c", old: oldNo++, new: newNo++, text: raw.startsWith(" ") ? raw.slice(1) : raw });
    }
  }
  if (rows.length && rows[rows.length - 1].t === "c" && rows[rows.length - 1].text === "") rows.pop();
  return rows;
}

function diffLineHtml(r, marked) {
  if (r.t === "h") {
    const label = r.sec ? `${r.text} ${r.sec}` : r.text;
    return `<div class="diff-hunk-row" title="${esc(r.text)}"><span class="dl-hunk-txt">${esc(label)}</span></div>`;
  }
  if (r.t === "m" || r.t === "x")
    return `<div class="diff-line diff-ctx"><span class="dl-fnd"></span><span class="dl-old"></span><span class="dl-new"></span><span class="dl-sign"></span><span class="dl-txt">${esc(r.text)}</span></div>`;
  const cls = r.t === "a" ? "diff-add" : r.t === "d" ? "diff-del" : "diff-ctx";
  const sign = r.t === "a" ? "+" : r.t === "d" ? "−" : "";
  /* Finding marker only when the rendered new-side line is in the map; a
     line outside the patch or a finding without a line stays unmarked.
     artifact.js maps diffLineHtml directly, so `marked` may be an index. */
  const isFinding = marked instanceof Set && r.t !== "d" && marked.has(Number(r.new));
  const mark = isFinding
    ? `<span class="dl-fnd" title="${esc(t("th.findings"))}" aria-hidden="true">●</span>`
    : `<span class="dl-fnd"></span>`;
  return `<div class="diff-line ${cls}${isFinding ? " diff-has-fnd" : ""}">${mark}<span class="dl-old">${r.old ?? ""}</span><span class="dl-new">${r.new ?? ""}</span><span class="dl-sign">${sign}</span><span class="dl-txt">${esc(r.text) || " "}</span></div>`;
}

const DIFF_LINE_CAP = 400;
function mountDiffBody(body, patch, marked) {
  if (!patch) {
    body.innerHTML = `<div class="faint" style="padding:10px 16px;font-size:12px">${esc(t("rv.files.patch_unavailable"))}</div>`;
    return;
  }
  const rows = parsePatchRows(patch);
  const paint = (rs) => { body.innerHTML = `<div class="diff-lines">${rs.map(r => diffLineHtml(r, marked)).join("")}</div>`; };
  if (rows.length <= DIFF_LINE_CAP) { paint(rows); return; }
  paint(rows.slice(0, DIFF_LINE_CAP));
  const more = document.createElement("div");
  more.className = "diff-more";
  const btn = document.createElement("button");
  btn.className = "btn btn-ghost btn-sm";
  btn.textContent = t("rv.files.show_all", { n: rows.length });
  btn.onclick = () => paint(rows);
  more.appendChild(btn);
  body.appendChild(more);
}

function diffNameHtml(filename) {
  const name = String(filename || "");
  const idx = name.lastIndexOf("/");
  if (idx === -1) return esc(name);
  return `<span class="diff-dir">${esc(name.slice(0, idx + 1))}</span><span class="diff-base">${esc(name.slice(idx + 1))}</span>`;
}

function diffFileRow(f, i) {
  const st = String(f.status || "").toUpperCase();
  const stCls = { A: "diff-st-a", M: "diff-st-m", D: "diff-st-d", R: "diff-st-r" }[st] || "";
  const stKey = { A: "diff.st.added", M: "diff.st.modified", D: "diff.st.deleted", R: "diff.st.renamed" }[st];
  return `<div class="diff-file" data-idx="${i}" data-file="${esc(f.filename)}">
    <div class="diff-file-head" role="button" tabindex="0" title="${esc(t("rv.files.toggle"))}">
      <span class="diff-chev">▸</span>
      <span class="diff-lang" aria-hidden="true">${esc((String(f.filename || "").split(".").pop() || "").slice(0, 2).toUpperCase())}</span>
      <span class="diff-st ${stCls}"${stKey ? ` title="${esc(t(stKey))}"` : ""}>${esc(st || "?")}</span>
      <span class="diff-name">${diffNameHtml(f.filename)}</span>
      <span class="diff-nums"><span class="pr-add">+${fmtNum(f.additions)}</span> <span class="pr-del">−${fmtNum(f.deletions)}</span></span>
      <label class="diff-viewed"><input type="checkbox" class="diff-viewed-cb"><span>${esc(t("rv.file.viewed"))}</span></label>
      <span class="diff-more-btn" aria-hidden="true">⋯</span>
    </div>
    <div class="diff-body" hidden></div>
  </div>`;
}

/* Files grouped by directory, Cubic-style: the group is a numbered heading,
   file cards follow in the same order the API returned them. */
function diffGroupKey(filename) {
  const name = String(filename || "");
  const idx = name.lastIndexOf("/");
  return idx === -1 ? "" : name.slice(0, idx);
}

function renderPrFiles(prd, repo, pr) {
  const el = $("#rvd-files"), note = $("#rvd-files-note");
  if (!el) return;
  const files = prd && Array.isArray(prd.files) ? prd.files : [];
  if (!files.length) {
    if (note) note.textContent = "";
    el.innerHTML = empty(t("rv.files.none"));
    return;
  }
  if (note) note.textContent = t("rv.files.note", { n: files.length });
  const shown = files.slice(0, 50);
  const groups = new Map();
  shown.forEach((f, i) => {
    const k = diffGroupKey(f.filename);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push([f, i]);
  });
  let gi = 0;
  el.innerHTML = [...groups.entries()].map(([dir, items]) => {
    gi += 1;
    return `<section class="diff-group">
      <div class="diff-group-head">
        <span class="diff-group-no">${String(gi).padStart(2, "0")}</span>
        <span class="diff-group-name">${esc(dir || t("rv.group.root"))}</span>
        <span class="diff-group-n">${items.length}</span>
      </div>
      ${items.map(([f, i]) => diffFileRow(f, i)).join("")}
    </section>`;
  }).join("") +
    (files.length > shown.length
      ? `<div class="faint" style="padding:8px 0;font-size:12px">${esc(t("rv.files.more", { n: files.length - shown.length }))}</div>`
      : "");
  el.querySelectorAll(".diff-file").forEach((row) => {
    const f = shown[+row.dataset.idx];
    if (!f) return;
    const head = row.querySelector(".diff-file-head");
    const body = row.querySelector(".diff-body");
    const key = repo + "|" + pr + "|" + f.filename;
    // Populated by renderPrFindings; null when findings are not loaded yet.
    const marked = (_fndLineMap && _fndLineMap.get(String(f.filename || ""))) || null;
    const open = () => {
      body.hidden = false;
      row.classList.add("open");
      if (!body.dataset.rendered) {
        body.dataset.rendered = "1";
        if (f.patch != null) {
          mountDiffBody(body, f.patch, marked);
        } else {
          body.innerHTML = `<div class="faint" style="padding:10px 16px;font-size:12px">${esc(t("diff.loading"))}</div>` + skel(3);
          ensurePrPatches(repo, pr).then(map => {
            if (map === null) { body.innerHTML = errBox(t("err.api")); return; }
            mountDiffBody(body, map.get(f.filename) || "", marked);
          });
        }
      }
      _openDiffFiles.add(key);
    };
    const close = () => {
      body.hidden = true;
      row.classList.remove("open");
      _openDiffFiles.delete(key);
    };
    const toggle = () => { body.hidden ? open() : close(); };
    head.onclick = toggle;
    head.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
      else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const heads = [...el.querySelectorAll(".diff-file-head")];
        const next = heads[heads.indexOf(head) + (e.key === "ArrowDown" ? 1 : -1)];
        if (next) next.focus();
      }
    };
    // The Viewed toggle must not collapse the file on click.
    const viewed = row.querySelector(".diff-viewed");
    if (viewed) viewed.onclick = (e) => e.stopPropagation();
    if (_openDiffFiles.has(key) && body.hidden) open();
  });
}

/* Right rail: reviewers, checks, grouped file tree. All three read data the
   page already has (/pr meta + run records); no extra endpoints. */
function renderRvdRight(prd, repo, pr, sorted) {
  const meta = prd && prd.meta && typeof prd.meta === "object" ? prd.meta : null;
  const rev = $("#rvd-reviewers");
  if (rev) {
    const user = meta && (meta.user && typeof meta.user === "object" ? meta.user.login : meta.user);
    rev.innerHTML = user
      ? `<label class="rvd-person"><input type="checkbox" checked><span class="rv-av sm" aria-hidden="true">${esc(String(user).slice(0, 2).toUpperCase())}</span><span class="rvd-person-name">${esc(user)}</span></label>
         <a class="rvd-person-add" href="${GH_PR_URL(repo, pr)}" target="_blank" rel="noopener">${esc(t("rv.reviewers.add"))}</a>`
      : `<div class="faint rvd-empty-note">${esc(t("rv.reviewers.none"))}</div>`;
  }
  const checks = $("#rvd-checks");
  if (checks) {
    const latest = (sorted || [])[0];
    if (!latest) {
      checks.innerHTML = `<div class="faint rvd-empty-note">${esc(t("rv.checks.none"))}</div>`;
    } else {
      const st = runStatus(latest);
      checks.innerHTML = `<div class="rvd-check">
        <span class="rvd-check-dot ${st === "done" ? "ok" : st === "failed" ? "err" : "wait"}" aria-hidden="true"></span>
        <span class="rvd-check-name">AI review</span>
        <span class="rvd-check-st">${esc(stLabel(st))}</span>
      </div>
      ${latest.gate_status ? `<div class="rvd-check"><span class="rvd-check-dot ${latest.gate_status === "passed" ? "ok" : latest.gate_status === "failed" ? "err" : "wait"}" aria-hidden="true"></span><span class="rvd-check-name">${esc(t("rv.checks.gate"))}</span><span class="rvd-check-st">${esc(t("art.gate." + latest.gate_status))}</span></div>` : ""}`;
    }
  }
  renderRvdTree(prd);
}

function renderRvdTree(prd) {
  const el = $("#rvd-tree"), note = $("#rvd-tree-note");
  if (!el) return;
  const files = prd && Array.isArray(prd.files) ? prd.files : [];
  if (note) note.textContent = files.length ? `(${files.length})` : "";
  if (!files.length) {
    el.innerHTML = `<div class="faint rvd-empty-note">${esc(t("rv.files.none"))}</div>`;
    return;
  }
  const q = (($("#rvd-tree-q") || {}).value || "").trim().toLowerCase();
  const groups = new Map();
  for (const f of files) {
    const k = diffGroupKey(f.filename);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(f);
  }
  let gi = 0;
  const html = [...groups.entries()].map(([dir, items]) => {
    const hits = items.filter(f => !q || String(f.filename || "").toLowerCase().includes(q));
    if (!hits.length) return "";
    gi += 1;
    return `<div class="rvd-tree-grp">
      <div class="rvd-tree-dir">${esc(dir || t("rv.group.root"))}</div>
      ${hits.map(f => `<button type="button" class="rvd-tree-file" data-file="${esc(f.filename)}">
        <span class="diff-lang" aria-hidden="true">${esc((String(f.filename || "").split(".").pop() || "").slice(0, 2).toUpperCase())}</span>
        <span class="rvd-tree-name">${esc(String(f.filename || "").split("/").pop())}</span>
      </button>`).join("")}
    </div>`;
  }).join("");
  el.innerHTML = html || `<div class="faint rvd-empty-note">${esc(t("rv.tree.none"))}</div>`;
  el.querySelectorAll(".rvd-tree-file").forEach(b => {
    b.onclick = () => {
      const target = [...document.querySelectorAll("#rvd-files .diff-file")]
        .find(r => r.dataset.file === b.dataset.file);
      if (!target) return;
      const body = target.querySelector(".diff-body");
      if (body && body.hidden) target.querySelector(".diff-file-head").click();
      target.scrollIntoView({ block: "start" });
    };
  });
}

/* Left column chat: a local transcript fed by the run ledger — no chat API
   exists, so each entry is an AI-review turn rendered as a message. */
function renderRvdChat(sorted) {
  const el = $("#rvd-chat");
  if (!el) return;
  const runs = (sorted || []).slice(0, 6);
  if (!runs.length) {
    el.innerHTML = `<div class="faint rvd-empty-note">${esc(t("rv.chat.none"))}</div>`;
    return;
  }
  el.innerHTML = runs.map(r => {
    const st = runStatus(r);
    const f = runFindings(r);
    const parts = [];
    if (f && f.p1 != null) {
      for (const [p, n] of [["P0", r.p0_count], ["P1", f.p1], ["P2", f.p2], ["P3", f.p3]]) {
        if (+n > 0) parts.push(`${p} ${n}`);
      }
    } else if (f && f.total != null) parts.push(String(f.total));
    const ts = runTs(r);
    return `<div class="rvd-msg">
      <div class="rvd-msg-ico" aria-hidden="true">${morphSvg(MORPH.prompt)}</div>
      <div class="rvd-msg-body">
        <div class="rvd-msg-head"><span>${esc(t("rv.chat.agent"))}</span><span class="faint">${ts ? esc(rvRel(ts)) : ""}</span></div>
        <div class="rvd-msg-txt">${esc(stLabel(st))}${parts.length ? " — " + esc(parts.join(", ")) : ""}</div>
      </div>
    </div>`;
  }).join("");
}

async function loadReviewDetail(repo, pr) {
  const [a, runs, prd, paused] = await Promise.all([
    api("/activity").catch(() => null),
    fetchRuns(`?repo=${encodeURIComponent(repo)}&pr=${encodeURIComponent(pr)}&limit=100`),
    api(`/pr?repo=${encodeURIComponent(repo)}&pr=${encodeURIComponent(pr)}&patches=summary`).catch(() => null),
    fetchPaused(),
  ]);
  if (paused !== null) _rvPaused = paused;
  const evEl = $("#rvd-events"), runEl = $("#rvd-runs");
  if (!evEl || !runEl) return;
  if (a === null && runs === null) setConn("err"); else setConn("ok");
  const sorted = Array.isArray(runs) ? runs.slice().sort((x, y) => runTs(y) - runTs(x)) : [];
  const numOrNull = (v) => {
    const n = typeof v === "number" ? v : parseFloat(v);
    return Number.isFinite(n) ? n : null;
  };
  const score = numOrNull(prd && prd.score) ??
    sorted.map(r => numOrNull(r && r.score)).find(v => v != null) ?? null;
  const authorFb = sorted.map(r => r && r.author).find(a => typeof a === "string" && a) || "";
  const verdict = (latestVerdicts(sorted, 1)[0] || {}).v || null;
  renderPrHead(prd, repo, pr, score, authorFb, verdict, sorted.length ? runTs(sorted[0]) : 0);
  renderPrArtifact(prd, sorted, repo, pr);
  renderPrTriage(sorted);
  renderPrFindings(prd, sorted, repo, pr);
  renderPrFiles(prd, repo, pr);
  renderRvdRight(prd, repo, pr, sorted);
  renderRvdChat(sorted);
  // The tree input lives outside the polled containers; rebind so its filter
  // always closes over the newest payload.
  const treeQ = $("#rvd-tree-q");
  if (treeQ) treeQ.oninput = debounce(() => renderRvdTree(prd), 150);
  // runs: authoritative when the endpoint exists; tolerate 404 with an empty state
  runEl.dataset.loaded = "1";
  const runNote = $("#rvd-run-note");
  if (runs === null) {
    runEl.innerHTML = empty(t("empty.runs"),
      `<div class="e-hint">${esc(t("empty.runs.hint"))}</div>`);
    if (runNote) runNote.textContent = "";
  } else {
    if (runNote) runNote.textContent = t("ev.ledger.note", { n: sorted.length });
    runEl.innerHTML = sorted.length ? `<table class="tbl"><thead><tr>
        <th>${t("th.when")}</th><th>${t("th.outcome")}</th><th title="${esc(t("tip.score"))}">${t("th.score")}</th><th title="${esc(t("tip.run_findings"))}">${t("th.sev")}</th>
        <th>${t("th.duration")}</th><th>${t("th.model")}</th><th>${t("th.trigger")}</th><th>${t("th.error")}</th>
      </tr></thead><tbody>${sorted.map(renderRunRow).join("")}</tbody></table>`
      : empty(t("empty.runs"), `<div class="e-hint">${esc(t("empty.runs.hint"))}</div>`);
    bindFndDetails(runEl);
    bindCopyButtons(runEl);
  }
  // timeline from log events
  const wantPr = prNum(pr);
  const events = ((a && Array.isArray(a.events)) ? a.events : (_rvEvents.length ? _rvEvents : []))
    .filter(e => wantPr && e.pr === wantPr && e.repo && sameRepo(e.repo, repo));
  const evNote = $("#rvd-ev-note");
  if (evNote) evNote.textContent = `${events.length}`;
  const histNote = $("#rvd-hist-note");
  if (histNote) histNote.textContent = t("rv.summary", { runs: sorted.length, events: events.length });
  evEl.dataset.loaded = "1";
  evEl.innerHTML = events.length ? `<table class="tbl"><thead><tr>
      <th>${t("th.when")}</th><th>${t("th.level")}</th><th>${t("th.command")}</th><th>${t("th.event")}</th><th></th>
    </tr></thead><tbody>${events.slice(0, 120).map(e => {
      const lv = lvlTitle(e.level);
      return `<tr>
        <td class="nowrap faint mono" style="font-size:11px">${esc(e.time ? e.time.slice(5, 19).replace("T", " ") : fmtClock(e.ts))}</td>
        <td><span class="lvl lvl-${e.level}"${lv ? ` title="${esc(lv)}"` : ""}>${e.level}</span></td>
        <td class="dim">${esc(e.command || "—")}</td>
        <td class="dim" style="max-width:480px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(e.message)}">${esc(e.message)}</td>
        <td class="nowrap">${e.repo && e.pr ? `<button class="btn btn-ghost btn-sm" data-repo="${esc(e.repo)}" data-pr="${esc(e.pr)}">${t("btn.retrigger")}</button>` : ""}</td>
      </tr>`;
    }).join("")}</tbody></table>` : empty(t("empty.pr_events"),
      `<div class="e-hint">${esc(t("empty.pr_events.hint"))}</div>`);
  evEl.querySelectorAll("[data-repo]").forEach(b => b.onclick = () => retrigger(b.dataset.repo, b.dataset.pr, b));
  if (a && Array.isArray(a.events)) { _rvEvents = a.events.filter(e => e.repo || e.pr); setConn("ok"); }
}

async function retrigger(repo, pr, btn) {
  if (btn) { btn.disabled = true; btn.textContent = "…"; }
  try {
    const r = await fetch(`${ROOT}retrigger?repo=${encodeURIComponent(repo)}&pr=${pr}`, { redirect: "manual" });
    if (r.status === 403) toast(t("toast.needs_token"), "err");
    else toast(t("toast.retriggered", { repo, pr }));
  } catch { toast(t("toast.retrigger_fail"), "err"); }
  if (btn) { btn.disabled = false; btn.textContent = t("btn.retrigger"); }
}
function retriggerAllInbox() {
  const rows = (_rvInboxAll.length ? _rvInboxAll : _rvInbox).slice(0, 10);
  if (!rows.length) { toast(t("empty.inbox"), "err"); return; }
  rows.forEach(g => retrigger(g.repo, g.pr, null));
}
