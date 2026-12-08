/* Shino Review ops console — vanilla JS, no dependencies. */
"use strict";

// Deploy-prefix aware: when served under a reverse-proxy path (e.g. /ai-review/),
// the script URL is <prefix>/dashboard/app.js — derive the prefix from it so all
// API/EventSource calls stay under the same mount. Defaults to "/" unchanged.
const ROOT = (() => {
  const s = document.currentScript && document.currentScript.src;
  if (!s) return "/";
  const i = s.indexOf("/dashboard/");
  return i >= 0 ? s.slice(0, i + 1) : "/";
})();
const API = ROOT + "api/dashboard";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const titles = { overview: 1, reviews: 1, stats: 1, eval: 1, benchmark: 1, wiki: 1, scan: 1, logs: 1, settings: 1 };

/* ---------- morphicons (lazy, optional) ---------- */
// Vendored ESM copy under web/vendor/morphicons — imported on first use (or
// idle) so a missing/offline module never breaks the UI; icons then stay as
// the static `d` rendered in markup.
const MORPH = {
  copy: "M10 8h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H10a2 2 0 0 1-2-2V10a2 2 0 0 1 2-2zM4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2",
  prompt: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M16 13H8M16 17H8M10 9H8",
  check: "M20 6 9 17l-5-5",
  pause: "M9 5v14M15 5v14",
  play: "m6 4 14 8-14 8V4z",
  refresh: "M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6",
};
let _morphMod = null, _morphLoad = null;
function loadMorphs() {
  if (_morphMod) return Promise.resolve(_morphMod);
  if (!_morphLoad)
    _morphLoad = import(ROOT + "dashboard/vendor/morphicons/dom.js")
      .then(m => (_morphMod = m)).catch(() => null);
  return _morphLoad;
}
const _morphs = new WeakMap(); // SVGPathElement -> { morph, icon }
// restIcon = the icon the path currently displays; used to seed the first
// createMorph so the first morphTo still animates from it.
function morphTo(pathEl, icon, spring, restIcon) {
  if (!pathEl) return;
  loadMorphs().then(mod => {
    if (!mod) { pathEl.setAttribute("d", icon); return; }
    if (!pathEl.isConnected) return;
    let e = _morphs.get(pathEl);
    if (!e) {
      const rest = restIcon || icon;
      e = { icon: rest, morph: mod.createMorph(pathEl, rest, { reducedMotion: "user" }) };
      _morphs.set(pathEl, e);
    }
    if (e.icon !== icon) { e.morph.morphTo(icon, spring || "snappy"); e.icon = icon; }
  }).catch(() => {});
}
function flashIcon(pathEl, baseIcon, ms = 1200) {
  if (!pathEl) return;
  morphTo(pathEl, MORPH.check, "snappy", baseIcon);
  clearTimeout(pathEl._morphT);
  pathEl._morphT = setTimeout(() => morphTo(pathEl, baseIcon, "snappy", MORPH.check), ms);
}
function morphSvg(d) {
  return `<svg class="morph-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
}
if (window.requestIdleCallback) requestIdleCallback(() => loadMorphs(), { timeout: 5000 });
else setTimeout(loadMorphs, 4000);

/* ---------- i18n ---------- */
const I18N = {
  en: {
    "nav.overview": "Now", "nav.reviews": "Reviews", "nav.stats": "Stats", "nav.eval": "Eval",
    "nav.benchmark": "Benchmark", "nav.wiki": "Wiki", "nav.scan": "Scan",
    "nav.logs": "Stream", "nav.settings": "Settings",
    "conn.ok": "linked", "conn.err": "offline", "conn.wait": "linking",
    "conn.title": "service link", "refresh.title": "Reload view (R)",

    "page.overview": "Now", "page.overview.note": "service state",
    "page.reviews": "Reviews", "page.reviews.note": "events parsed from the service log",
    "page.stats": "Stats", "page.stats.note": "aggregated review runs & findings",
    "page.eval": "Eval", "page.eval.note": "benchmarks & verifier history",
    "page.benchmark": "Benchmark", "page.benchmark.note": "eval runs, compared",
    "page.wiki": "Wiki", "page.wiki.note": "repository structure & overview",
    "page.scan": "Codebase scan", "page.scan.note": "static rules over the repo",
    "page.logs": "Stream", "page.logs.note": "live service log",
    "page.settings": "Settings", "page.settings.note": "effective runtime config — edits apply to new requests",

    "ov.queue": "Dispatch queue", "ov.queue.note": "coalesced per-PR reviews",
    "ov.stale": "refresh failing — last updated {ago} ago",
    "ov.status.ok": "Operational", "ov.status.degraded": "Degraded",
    "ov.status.unknown": "Status unknown",
    "ov.sub": "uptime {uptime} · pid {pid} · log {log}",
    "ov.breakers": "Model breakers", "ov.breakers.note": "open circuits retry automatically",
    "ov.chain": "Fallback chain", "ov.chain.note": "primary first, then in order",
    "ov.events": "Recent events", "ov.events.note": "from the service log",
    "ov.err_bars": "Errors / min — last hour", "tip.ov_err_bars": "ERROR+CRITICAL log lines bucketed per minute over the parsed log tail",
    "stat.uptime": "Uptime", "stat.in_review": "In review",
    "stat.queue": "Queue depth", "stat.breakers_open": "Breakers open", "stat.errors": "Errors · log tail",
    "stat.pid": "pid {pid}", "stat.reruns": "{n} rerun(s) waiting", "stat.models": "{n} models",
    "th.repo": "Repository", "th.pr": "PR", "th.state": "State", "th.elapsed": "Elapsed", "th.rerun": "Rerun",
    "st.running": "running", "st.idle": "idle", "st.queued": "queued",
    "empty.queue": "No reviews in flight.",
    "empty.breakers": "No breaker state recorded yet.",
    "empty.chain": "Model chain unavailable.",
    "th.when": "When", "th.level": "Level", "th.event": "Event",
    "empty.events": "Quiet — no events in the log tail.",
    "err.api": "Dashboard API unreachable", "err.retry": "— retrying on next poll",

    "rv.filter_ph": "Filter — repo:, pr:, level: or text…",
    "btn.reload": "Reload",
    "rv.counts": "{shown} shown · {errs} errors · {warns} warnings",
    "empty.rv_filter": "No events match that filter.",
    "empty.rv_none": "No review events recorded yet.",
    "th.command": "Command",
    "btn.retrigger": "retrigger",
    "toast.needs_token": "Retrigger needs a token — use the /retrigger link",
    "toast.retriggered": "Retrigger sent — {repo} #{pr}",
    "toast.retrigger_fail": "Retrigger request failed",

    "ev.recall_judge": "Recall & judge score", "ev.recall_judge.note": "real-pipeline runs, last 24",
    "ev.recall_lbl": "Recall rate", "ev.judge_lbl": "Judge score / 5",
    "empty.no_runs": "No pipeline runs yet.", "empty.no_judge": "No judge scores yet.",
    "empty.eval_runs.hint": "Start one with “Run evals” above.",
    "ev.ledger": "Run ledger", "ev.ledger.note": "{n} recorded",
    "th.run_at": "Run at", "th.mode": "Mode", "th.cases": "Cases", "th.recall": "Recall",
    "th.p1": "P1", "th.fp": "FP", "th.judge": "Judge", "th.duration": "Duration",
    "empty.eval_runs": "No eval runs recorded.",
    "ev.verdicts": "Verifier verdicts", "ev.verdicts.note": "kept / dropped / confirmed per file",
    "th.file": "File", "th.kept": "Kept", "th.dropped": "Dropped",
    "th.confirmed": "Confirmed", "th.refuted": "Refuted",
    "empty.case_files": "No verifier case files.",
    "ev.specs": "Spec suites", "ev.specs.note": "{n} registered", "empty.specs": "No spec files.",
    "err.eval": "Could not load eval data",

    "bm.latest": "Latest run",
    "bm.recall": "Recall", "bm.judge": "Judge", "bm.p1": "P1 caught",
    "bm.fp": "False positives", "bm.duration": "Duration",
    "bm.delta": "vs previous",
    "bm.comparison": "Run comparison", "bm.comparison.note": "delta vs previous run",
    "bm.best": "best recall",
    "empty.benchmark": "No eval runs recorded yet.",
    "empty.benchmark.hint": "Runs appear here after the first eval completes.",
    "bm.research": "Research notes", "bm.research.note": "titles from research/benchmark*.md",
    "th.title": "Title", "th.size": "Size",
    "empty.bench_files": "No research benchmark notes found.",
    "err.benchmark": "Could not load benchmark data",
    "cmp.title": "Compare runs", "cmp.note": "pick any two — Δ = B − A",
    "cmp.a": "Baseline A", "cmp.b": "Candidate B", "cmp.delta": "Δ (B−A)",
    "th.tokens": "Tokens", "tk.per_run": "Tokens / run",
    "bm.trends": "Trends", "bm.trends.note": "recall & judge across runs",

    "wk.repo": "Repository", "wk.generate": "Generate", "wk.generating": "Generating…",
    "wk.generated": "Wiki refreshed", "wk.files": "Files", "wk.dirs": "Directories",
    "wk.langs": "Languages", "wk.readme": "README", "wk.no_readme": "No README found.",
    "wk.top_dirs": "Top directories", "wk.count": "files",
    "wk.gnx": "GitNexus indexed", "wk.cgx": "CodeGraph indexed",
    "wk.structural": "Structural wiki", "wk.gnx_note": "Deep wiki requires a GitNexus index — not present yet.",
    "wk.search_ph": "Search repositories…", "wk.repos": "{n} repositories",
    "wk.local": "local", "wk.reviews": "{n} reviews", "wk.no_repos": "No repositories found.",
    "wk.unavailable": "Wiki for this repository requires a GitNexus index — not set up yet.",
    "wk.root": "Root",
    "wk.open": "Open", "wk.sync": "Sync", "wk.back": "All repositories",
    "wk.updated": "Updated {ago} ago", "wk.pages_n": "{n} pages",
    "wk.no_wiki": "No wiki yet", "wk.pages": "Pages",
    "wk.gen_ai": "AI-generated", "wk.cta_sub": "{files} files · {dirs} directories — generate a wiki for this repository",

    "sc.files": "Files scanned", "sc.findings": "Findings", "sc.high": "High",
    "sc.medium": "Medium", "sc.low": "Low", "sc.all": "All",
    "sc.rule": "Rule", "sc.location": "Location", "sc.snippet": "Snippet",
    "sc.filter_rule": "Filter by rule…", "sc.occurrences": "{n} occurrences",
    "sc.detail": "Finding detail", "sc.same_file": "Same rule in this file",
    "sc.rescan": "Rescan", "sc.scanning": "Scanning…",
    "sc.empty": "No findings match the current filters.",
    "sc.generated": "Scan completed in {ms} ms",

    "lg.filter_ph": "Filter — e.g. ERROR, Kondate, timeout",
    "lg.follow": "follow", "lg.pause": "pause", "lg.resume": "resume",
    "lg.connecting": "connecting…",
    "lg.errs": "{n} err", "lg.warns": "{n} warn", "lg.lines": "{n} lines",

    "set.groups.model": "Model & provider", "set.groups.github": "GitHub app",
    "set.groups.openai": "OpenAI endpoint", "set.groups.review": "Review pipeline",
    "set.groups.skills": "Skills",
    "set.note_restart": "edits persist to repo_memory/dashboard_overrides.toml · apply to new requests",
    "set.loading": "Loading settings…", "empty.settings": "No settings reported.",
    "err.settings": "Could not load settings",
    "err.generic": "Something went wrong", "empty.generic": "Nothing here yet.",
    "set.edit": "Edit", "set.save": "Save", "set.cancel": "Cancel",
    "set.saved": "Saved — {key}", "set.save_fail": "Save failed",
    "set.rejected": "Rejected: {keys}", "set.overridden": "override",
    "set.save_changes": "Save changes", "set.discard": "Discard",
    "set.unsaved": "{n} unsaved", "set.overrides": "{n} overridden",
    "set.sub.chunking": "Chunking", "set.sub.business": "Business-logic pass",
    "set.sub.verification": "Finding verification", "set.sub.learnings": "Learnings",
    "set.sub.output": "Output & publishing",
    "llm.title": "LLM connection",
    "llm.note": "gateway endpoint & API key — key stored in settings_prod/.secrets.toml",
    "llm.key_hint": "LLM gateway API key — stored in the secrets file, never displayed",
    "llm.key_set": "••••{hint} (set — leave blank to keep)",
    "llm.key_unset": "not set",
    "llm.src_env": "key provided by environment",
    "llm.clear_key": "Clear key",
    "llm.saved": "LLM config saved", "llm.cleared": "API key cleared",
    "llm.no_change": "No changes to save",

    "rv.inbox": "PR inbox", "rv.inbox.note": "one row per PR — events and run history merged",
    "rv.paused": "paused", "tip.paused": "Auto-reviews paused by {by} at {when} — /resume re-enables",
    "rv.raw": "Raw event feed", "rv.raw.note": "{n} events",
    "empty.inbox": "No reviews yet — inbox rows appear once the service logs PR activity.",
    "empty.inbox_filter": "No inbox rows match the current filters.",
    "empty.open_stream": "Open live Stream",
    "rv.outcome": "Outcome", "rv.outcome.all": "All outcomes",
    "rv.outcome.success": "Success", "rv.outcome.failure": "Failures",
    "rv.repo.all": "All repos", "rv.repo.filter": "Filter by repository",
    "th.last": "Last seen", "th.findings": "Findings",
    "st.reviewing": "reviewing", "st.done": "done", "st.failed": "failed",
    "rv.open_gh": "Open on GitHub", "rv.back": "All reviews",
    "rv.detail.note": "PR metadata, findings & diff — run history and timeline below",
    "rv.runs": "Run history", "rv.timeline": "Event timeline",
    "rv.summary": "{runs} runs · {events} events",
    "empty.runs": "No recorded runs for this PR.",
    "empty.runs.hint": "Run records are appended after each /review finishes.",
    "empty.pr_events": "No events recorded for this PR.",
    "empty.pr_events.hint": "Events appear here once the service logs activity for this PR.",
    "fnd.copy": "Copy file:line + title", "fnd.copied": "Finding copied to clipboard",
    "fnd.copy_fail": "Copy failed — clipboard unavailable", "fnd.open_file": "Open this file on GitHub",
    "tip.pr_num": "Pull request number parsed from the webhook api_url",
    "tip.run_outcome": "Latest recorded outcome for this run",
    "tip.run_findings": "Findings emitted, split by severity",
    "tip.run_model": "Model that produced the review",
    "tip.run_error": "Error detail when the run failed",
    "tip.retrigger": "Queue a fresh /review for this PR — coalesces if one is running",
    "th.outcome": "Outcome", "th.trigger": "Trigger", "th.model": "Model", "th.error": "Error",
    "th.sev": "P1/P2/P3", "th.score": "Score",
    "rv.fnd.none": "No findings recorded for this run.",
    "rv.findings.title": "Findings", "rv.findings.note": "from the latest completed run",
    "rv.findings.latest": "latest run", "rv.findings.pending": "Findings appear here when the review completes.",
    "rv.findings.count": "{n} findings", "rv.findings.clean": "No findings — this review came back clean.",
    "rv.hist.title": "History", "rv.hist.note": "runs & event timeline",
    "rv.pr.meta_err": "PR metadata unavailable — the /pr endpoint is missing or returned an error.",
    "rv.state.open": "open", "rv.state.merged": "merged", "rv.state.closed": "closed", "rv.state.other": "unknown",
    "rv.pr.author": "Author", "rv.pr.base": "base ref", "rv.pr.head": "head ref",
    "rv.stat.additions": "additions", "rv.stat.deletions": "deletions", "rv.stat.files": "files changed",
    "rv.files.title": "Files changed", "rv.files.note": "{n} files", "rv.files.toggle": "Show / hide patch",
    "rv.files.none": "No file data — the /pr endpoint is unavailable or the diff is empty.",
    "rv.files.patch_unavailable": "patch unavailable (too large)",
    "rv.files.show_all": "Show all {n} lines", "rv.files.more": "…and {n} more files",
    "rv.files.expand_all": "Expand all", "rv.files.collapse_all": "Collapse all",
    "tip.files_expand": "Expand every changed file's diff", "tip.files_collapse": "Collapse every changed file",
    "diff.st.added": "added", "diff.st.modified": "modified", "diff.st.deleted": "deleted", "diff.st.renamed": "renamed",
    "fnd.details": "Details", "fnd.reasoning": "Reasoning", "fnd.suggestion": "Suggestion",
    "fnd.confidence": "Confidence",
    "fnd.copy_prompt": "Copy as fix prompt", "fnd.copied_prompt": "Fix prompt copied to clipboard",
    "rv.score": "Merge readiness {score}/5",
    "tip.score": "Latest review score — merge readiness out of 5",
    "art.title": "Review artifact", "art.note": "deterministic report from the latest run",
    "art.verdict.approve": "Approve", "art.verdict.approve_comments": "Approve with comments",
    "art.verdict.changes_suggested": "Changes suggested", "art.verdict.request_changes": "Request changes",
    "art.verdict.none": "No verdict", "art.verdict.partial": "Partial — verification incomplete",
    "art.merge": "Merge readiness", "art.findings": "{n} findings in {f} files",
    "art.clean": "No findings — this review came back clean.",
    "art.unver": "Not verifiable from diff", "art.unver.note": "{n} findings could not be anchored to diff lines — weigh them with extra care.",
    "art.outdated": "head moved since this run", "art.outdated.note": "Artifact covers {sha}; the PR head is now {head}. Findings may be stale — consider retriggering.",
    "art.moved": "head moved since this run — no finding files were touched, findings are unaffected.",
    "art.no_run": "No completed review run yet — the artifact appears after the first successful review.",
    "art.failed": "Latest run failed before producing a review.", "art.failed.note": "No artifact exists for this run.",
    "art.evidence": "Evidence", "art.latest": "latest run",
    "art.pick_run": "Pick a run", "art.export_json": "Export JSON",
    "art.copied_json": "Artifact JSON copied to clipboard",
    "ov.verdicts": "Latest verdicts", "ov.verdicts.note": "newest completed review per PR",
    "empty.verdicts": "No completed reviews yet.",
    "rv.triage.title": "Static analysis", "rv.triage.note": "{n} triage items",
    "rv.triage.more": "+{n} more", "tip.triage": "Static-analysis findings reported by the reviewer",

    "pal.open": "Command palette", "pal.ph": "Type a command or search…",
    "pal.empty": "No matches.", "pal.hint": "↑↓ move · ↵ select · esc close",
    "act.refresh": "Reload current view",
    "act.lang": "Toggle language (EN ⇄ VI)",
    "act.retrigger_all": "Retrigger every PR in the inbox",
    "act.goto": "Go to",
    "kbd.title": "Keyboard shortcuts", "kbd.help": "Keyboard shortcuts",
    "kbd.help_toggle": "Show / hide this help",
    "kbd.filter_focus": "Focus the filter box on this page",
    "kbd.tabs": "Jump to a section (1–7)",
    "kbd.go": "Go to a section — press G then the letter (o r s e b l t)",
    "kbd.inbox_nav": "Reviews inbox — j/k move, Enter opens the PR",
    "kbd.close": "Close the topmost overlay",

    "an.title": "Review analytics", "an.note": "aggregated review runs",
    "an.reviews": "Reviews", "an.success": "Success rate", "an.avg_dur": "Avg duration",
    "an.findings": "Findings by severity", "an.per_day": "Reviews per day",
    "an.findings_none": "No findings recorded yet.",
    "an.top_repos": "Top repositories", "an.models": "Model usage",

    "stats.findings": "Findings", "stats.trend": "Findings per day",
    "stats.by_file": "Findings by file", "stats.by_file.note": "files flagged most often",
    "stats.per_repo": "Per repository", "stats.per_model": "Per model",
    "stats.commands": "Commands", "stats.outcomes": "Outcomes",
    "stats.top_errors": "Top errors", "stats.count": "Count",
    "stats.calls": "Calls", "stats.failures": "Failures",
    "stats.empty": "No analytics data yet.",
    "err.stats": "Could not load analytics",
    "th.p0": "P0", "th.p2": "P2", "th.p3": "P3",
    "tip.stats_by_file": "Files with the most findings — worst severity seen",
    "tip.stats_trend": "Findings emitted per day",
    "tip.stats_repo": "Aggregated per repository",
    "tip.stats_model": "Aggregated per model",
    "stats.all_findings": "All findings", "stats.all_findings.note": "every recorded finding across runs",
    "stats.fnd_filter_ph": "Filter findings…", "stats.fnd_filter_aria": "Filter findings",
    "stats.sev_all": "All", "stats.export_csv": "Export CSV",
    "stats.verdict_dist.note": "latest verdict per PR",
    "stats.fnd_showing": "showing first {shown} of {total}",
    "pg.prev": "← Prev", "pg.next": "Next →",
    "pg.info": "{from}–{to} of {total}", "pg.aria": "Table pages",
    "stats.per_author": "Per author", "tip.stats_author": "Aggregated per PR author",
    "stats.author_none": "No author data yet — older runs don't record an author.",
    "stats.resolution": "PR resolution", "tip.stats_resolution": "Merged/closed PRs joined to their last review",
    "stats.outdated": "Outdated findings rate",
    "stats.merged": "Merged", "stats.closed": "Closed",
    "stats.findings_at_close": "Findings at last review", "stats.score_at_close": "Avg score",
    "stats.memory": "Repo memory", "stats.memory.note": "{n} repos · learnings newest first",
    "stats.memory.empty": "No learnings recorded yet.",
    "stats.memory.count": "{n} learnings", "stats.memory.fb": "Feedback verdicts",
    "empty.all_findings": "No findings recorded yet.", "empty.fnd_filter": "No findings match the current filters.",
    "err.findings": "Could not load findings",
    "stats.failed": "failed",

    "chart.empty": "No data yet.", "chart.show_table": "Show table",
    "tk.title": "Token usage", "tk.note": "{n} runs with usage data",
    "tk.total": "Total tokens", "tk.prompt": "Prompt tokens",
    "tk.completion": "Completion tokens", "tk.cache_read": "Cache read",
    "tk.cache_write": "Cache write", "tk.prompt_other": "Uncached prompt",
    "tk.cost": "Cost", "tk.cache_hit": "Cache hit rate",
    "tk.per_day": "Tokens per day", "tk.per_model": "Tokens by model",
    "tk.mix": "Token mix", "tk.runs": "{n} runs",
    "tk.delta_tip": "vs previous 7 days",

    "ev.run": "Run evals", "ev.running": "Running…",
    "ev.busy": "An eval run is already in progress",
    "ev.job": "Eval job {id} — {status}",
    "err.eval_run": "Could not start eval run",
    "toast.eval_started": "Eval run started — job {id}",

    "tip.uptime": "Wall-clock time since the service process started",
    "tip.queue": "PRs currently in the dispatch queue (running + reruns waiting)",
    "tip.in_review": "Reviews in flight plus reruns queued in the dispatch queue",
    "tip.breakers": "Models currently in circuit-open cooldown after failures",
    "tip.errors": "ERROR/CRITICAL lines counted in the tail of the service log",
    "tip.breaker_open": "Circuit open: model is in cooldown after failures; retries resume automatically",
    "tip.breaker_closed": "Circuit closed: model is healthy",
    "tip.breaker_kind": "server = provider 5xx/timeout, quota = rate-limit quota exhausted",
    "tip.chain_primary": "Primary model — first choice for every LLM call",
    "tip.chain_fallback": "Fallback {n} — used when earlier models fail",
    "tip.recall_col": "Fraction of seeded true-positive bugs the reviewer caught",
    "tip.p1_col": "Severity-P1 bugs caught / total seeded",
    "tip.fp_col": "False-positive findings emitted",
    "tip.judge_col": "LLM judge score out of 5",
    "tip.duration_col": "Wall-clock duration of the eval run",
    "tip.delta_col": "Change vs previous recorded run",
    "tip.best": "Best recall across recorded runs",
    "tip.spec_suite": "Eval spec suite — structured cases run by evals/runner.py",
    "lvl.title.INFO": "Informational log",
    "lvl.title.WARNING": "Something degraded but recovered or tolerated",
    "lvl.title.ERROR": "Operation failed — check Stream tab",
    "lvl.title.CRITICAL": "Critical failure — check Stream tab",
    "set.hint.fallback": "Configuration value",

    "nav.tip.overview": "Service health, queue, breakers",
    "nav.tip.reviews": "Review inbox, run history, raw events",
    "nav.tip.stats": "Aggregated review statistics & breakdowns",
    "nav.tip.eval": "Eval runner history & verifier stats",
    "nav.tip.benchmark": "Benchmark runs vs previous",
    "nav.tip.wiki": "Repository wiki — structure, languages, README",
    "nav.tip.scan": "Static codebase scan — rules, severity, occurrences",
    "nav.tip.logs": "Live service log",
    "nav.tip.settings": "Effective configuration — writable keys persist as overrides",
    "conn.tip": "Green = API reachable, red = unreachable",
    "clock.tip": "Local server time",
    "aria.sections": "Sections", "aria.lang": "Language",
    "rv.filter_aria": "Filter reviews", "lg.filter_aria": "Filter logs",
    "tip.log_filter": "Case-insensitive substring filter over the visible buffer",
    "tip.autoscroll": "Auto-scroll to newest lines",
    "tip.log_pause": "Pause/resume rendering — stream keeps buffering",

    "set.hint.model": "Primary LLM model used for review calls",
    "set.hint.fallback_models": "Ordered fallback models tried when earlier ones fail",
    "set.hint.model_weak": "Cheaper model used for lightweight tasks",
    "set.hint.ai_timeout": "Per-call LLM timeout in seconds; free-tier models need ~300",
    "set.hint.http_request_timeout": "HTTP timeout for outbound API requests",
    "set.hint.num_retries": "Retries per failed LLM call before falling back",
    "set.hint.retry_same_model_on_timeout": "Retry the same model after a timeout",
    "set.hint.retry_same_model_on_length": "Retry the same model after a length error",
    "set.hint.response_language": "Language used for review output",
    "set.hint.log_level": "Minimum log level emitted by the service",
    "set.hint.max_output_tokens": "Maximum tokens requested per LLM response",
    "set.hint.deployment_type": "GitHub integration mode: app or actions",
    "set.hint.app_id": "GitHub App ID used for webhook authentication",
    "set.hint.installation_id": "GitHub App installation ID on the target account",
    "set.hint.api_base": "Base URL of the OpenAI-compatible API endpoint",
    "set.hint.enable_large_pr_chunking": "Split oversized PR diffs into chunks for review",
    "set.hint.max_number_of_calls": "Maximum LLM calls allowed per review run",
    "set.hint.semantic_chunking": "Group diff hunks semantically before review",
    "set.hint.chunk_prior_findings_summary": "Summarize prior findings when chunking",
    "set.hint.business_logic_pass_enabled": "Extra pass checking business-logic regressions",
    "set.hint.business_logic_pass_model": "Model used for the business-logic pass",
    "set.hint.business_logic_pass_timeout_seconds": "Timeout for the business-logic pass",
    "set.hint.business_logic_pass_repo_context_max_chars": "Max repo context chars for the pass",
    "set.hint.business_logic_pass_max_chunks": "Max chunks the business-logic pass reviews",
    "set.hint.finding_verification_enabled": "Verify emitted findings before publishing",
    "set.hint.finding_verification_batch_size": "Findings verified per batch",
    "set.hint.finding_verification_timeout_seconds": "Timeout per verification batch",
    "set.hint.finding_verification_total_timeout_seconds": "Total timeout for verification",
    "set.hint.learnings_enabled": "Capture repo learnings and inject them into reviews",
    "set.hint.learnings_max_chars": "Max characters of learnings injected per review",
    "set.hint.inline_key_issues": "Post key issues as inline PR comments",
    "set.hint.persistent_inline_comments": "Keep inline comments across review runs",
    "set.hint.num_max_findings": "Maximum findings reported per review",
    "set.hint.enable_review_skip": "Skip review when the diff is trivial",
    "set.hint.final_update_message": "Message posted when the review finishes",
    "set.hint.enable_intro_text": "Post an intro comment on the PR",
    "set.hint.enable_help_text": "Post a help/usage comment on the PR",
    "set.hint.enable_review_coverage_footer": "Append a coverage footer to the review",
    "set.hint.require_risk_assessment": "Require a risk assessment in the review",
    "set.hint.require_merge_recommendation": "Require a merge recommendation",
    "set.hint.require_failure_modes": "Require listed failure modes in the review",
    "set.hint.review_dimensions_enabled": "Enable per-dimension review checks",
    "set.hint.enabled": "Enable this feature group",
    "set.hint.paths": "Paths/globs this feature applies to",
    "set.hint.max_skills_tokens": "Token budget for skills context",
  },
  vi: {
    "nav.overview": "Hiện tại", "nav.reviews": "Đánh giá", "nav.stats": "Thống kê", "nav.eval": "Eval",
    "nav.benchmark": "Benchmark", "nav.wiki": "Wiki", "nav.scan": "Quét mã",
    "nav.logs": "Luồng log", "nav.settings": "Cài đặt",
    "conn.ok": "đã kết nối", "conn.err": "mất kết nối", "conn.wait": "đang kết nối",
    "conn.title": "liên kết dịch vụ", "refresh.title": "Tải lại (R)",

    "page.overview": "Hiện tại", "page.overview.note": "trạng thái dịch vụ",
    "page.reviews": "Đánh giá", "page.reviews.note": "sự kiện đọc từ log dịch vụ",
    "page.stats": "Thống kê", "page.stats.note": "tổng hợp các lần chạy review & findings",
    "page.eval": "Eval", "page.eval.note": "benchmark & lịch sử verifier",
    "page.benchmark": "Benchmark", "page.benchmark.note": "các lần chạy eval, so sánh",
    "page.wiki": "Wiki", "page.wiki.note": "cấu trúc & tổng quan repository",
    "page.scan": "Quét codebase", "page.scan.note": "rule tĩnh trên repo",
    "page.logs": "Luồng log", "page.logs.note": "log dịch vụ trực tiếp",
    "page.settings": "Cài đặt", "page.settings.note": "cấu hình hiệu lực — chỉnh sửa áp dụng cho request mới",

    "ov.queue": "Hàng đợi dispatch", "ov.queue.note": "review được gộp theo PR",
    "ov.stale": "lỗi làm mới — cập nhật lần cuối {ago} trước",
    "ov.status.ok": "Hoạt động bình thường", "ov.status.degraded": "Suy giảm",
    "ov.status.unknown": "Chưa rõ trạng thái",
    "ov.sub": "uptime {uptime} · pid {pid} · log {log}",
    "ov.breakers": "Bộ ngắt mạch model", "ov.breakers.note": "mạch hở tự thử lại",
    "ov.chain": "Chuỗi fallback", "ov.chain.note": "model chính trước, rồi theo thứ tự",
    "ov.events": "Sự kiện gần đây", "ov.events.note": "từ log dịch vụ",
    "ov.err_bars": "Lỗi / phút — 1 giờ qua", "tip.ov_err_bars": "Dòng log ERROR+CRITICAL gộp theo phút trong phần cuối log đã đọc",
    "stat.uptime": "Thời gian chạy", "stat.in_review": "Đang review",
    "stat.queue": "Độ sâu hàng đợi", "stat.breakers_open": "Mạch đang hở", "stat.errors": "Lỗi · cuối log",
    "stat.pid": "pid {pid}", "stat.reruns": "{n} lượt chạy lại đang chờ", "stat.models": "{n} model",
    "th.repo": "Repository", "th.pr": "PR", "th.state": "Trạng thái", "th.elapsed": "Đã chạy", "th.rerun": "Chạy lại",
    "st.running": "đang chạy", "st.idle": "rảnh", "st.queued": "đã xếp hàng",
    "empty.queue": "Không có review nào đang chạy.",
    "empty.breakers": "Chưa có trạng thái circuit nào được ghi.",
    "empty.chain": "Không có chuỗi model.",
    "th.when": "Thời điểm", "th.level": "Mức", "th.event": "Sự kiện",
    "empty.events": "Yên tĩnh — không có sự kiện trong log.",
    "err.api": "Không kết nối được Dashboard API", "err.retry": "— sẽ thử lại ở lần poll sau",

    "rv.filter_ph": "Lọc — repo:, pr:, level: hoặc văn bản…",
    "btn.reload": "Tải lại",
    "rv.counts": "{shown} hiển thị · {errs} lỗi · {warns} cảnh báo",
    "empty.rv_filter": "Không có sự kiện khớp bộ lọc.",
    "empty.rv_none": "Chưa có sự kiện review nào.",
    "th.command": "Lệnh",
    "btn.retrigger": "chạy lại",
    "toast.needs_token": "Cần token để retrigger — dùng liên kết /retrigger",
    "toast.retriggered": "Đã gửi retrigger — {repo} #{pr}",
    "toast.retrigger_fail": "Gửi retrigger thất bại",

    "ev.recall_judge": "Recall & điểm judge", "ev.recall_judge.note": "các lần chạy pipeline thật, 24 gần nhất",
    "ev.recall_lbl": "Tỷ lệ recall", "ev.judge_lbl": "Điểm judge / 5",
    "empty.no_runs": "Chưa có lần chạy pipeline nào.", "empty.no_judge": "Chưa có điểm judge nào.",
    "empty.eval_runs.hint": "Bắt đầu bằng nút “Chạy eval” ở trên.",
    "ev.ledger": "Các lần chạy", "ev.ledger.note": "{n} bản ghi",
    "th.run_at": "Thời điểm", "th.mode": "Chế độ", "th.cases": "Cases", "th.recall": "Recall",
    "th.p1": "P1", "th.fp": "FP", "th.judge": "Judge", "th.duration": "Thời lượng",
    "empty.eval_runs": "Chưa có lần chạy eval nào.",
    "ev.verdicts": "Kết quả verifier", "ev.verdicts.note": "giữ / loại / xác nhận theo file",
    "th.file": "File", "th.kept": "Giữ", "th.dropped": "Loại",
    "th.confirmed": "Xác nhận", "th.refuted": "Bác bỏ",
    "empty.case_files": "Không có file case verifier.",
    "ev.specs": "Spec suites", "ev.specs.note": "{n} đã đăng ký", "empty.specs": "Không có file spec.",
    "err.eval": "Không tải được dữ liệu eval",

    "bm.latest": "Lần chạy gần nhất",
    "bm.recall": "Recall", "bm.judge": "Judge", "bm.p1": "P1 bắt được",
    "bm.fp": "False positive", "bm.duration": "Thời lượng",
    "bm.delta": "so với lần trước",
    "bm.comparison": "So sánh các lần chạy", "bm.comparison.note": "delta so với lần chạy trước",
    "bm.best": "recall cao nhất",
    "empty.benchmark": "Chưa có lần chạy eval nào.",
    "empty.benchmark.hint": "Các lần chạy xuất hiện sau khi eval đầu tiên hoàn tất.",
    "bm.research": "Ghi chú nghiên cứu", "bm.research.note": "tiêu đề từ research/benchmark*.md",
    "th.title": "Tiêu đề", "th.size": "Kích thước",
    "empty.bench_files": "Không tìm thấy ghi chú benchmark nào.",
    "err.benchmark": "Không tải được dữ liệu benchmark",
    "cmp.title": "So sánh các lần chạy", "cmp.note": "chọn bất kỳ 2 lần — Δ = B − A",
    "cmp.a": "Mốc A", "cmp.b": "Ứng viên B", "cmp.delta": "Δ (B−A)",
    "th.tokens": "Token", "tk.per_run": "Token / lần chạy",
    "bm.trends": "Xu hướng", "bm.trends.note": "recall & judge qua các lần chạy",

    "wk.repo": "Repository", "wk.generate": "Tạo wiki", "wk.generating": "Đang tạo…",
    "wk.generated": "Đã làm mới wiki", "wk.files": "Tệp", "wk.dirs": "Thư mục",
    "wk.langs": "Ngôn ngữ", "wk.readme": "README", "wk.no_readme": "Không tìm thấy README.",
    "wk.top_dirs": "Thư mục chính", "wk.count": "tệp",
    "wk.gnx": "Đã index GitNexus", "wk.cgx": "Đã index CodeGraph",
    "wk.structural": "Wiki cấu trúc", "wk.gnx_note": "Wiki sâu cần index GitNexus — chưa có.",
    "wk.search_ph": "Tìm repository…", "wk.repos": "{n} repository",
    "wk.local": "cục bộ", "wk.reviews": "{n} review", "wk.no_repos": "Không tìm thấy repository.",
    "wk.unavailable": "Wiki cho repository này cần index GitNexus — chưa được cài đặt.",
    "wk.root": "Gốc",
    "wk.open": "Mở", "wk.sync": "Đồng bộ", "wk.back": "Tất cả repository",
    "wk.updated": "Cập nhật {ago} trước", "wk.pages_n": "{n} trang",
    "wk.no_wiki": "Chưa có wiki", "wk.pages": "Trang",
    "wk.gen_ai": "AI tạo", "wk.cta_sub": "{files} tệp · {dirs} thư mục — tạo wiki cho repository này",

    "sc.files": "Tệp đã quét", "sc.findings": "Findings", "sc.high": "Nghiêm trọng",
    "sc.medium": "Trung bình", "sc.low": "Thấp", "sc.all": "Tất cả",
    "sc.rule": "Rule", "sc.location": "Vị trí", "sc.snippet": "Đoạn mã",
    "sc.filter_rule": "Lọc theo rule…", "sc.occurrences": "{n} lần xuất hiện",
    "sc.detail": "Chi tiết finding", "sc.same_file": "Cùng rule trong tệp này",
    "sc.rescan": "Quét lại", "sc.scanning": "Đang quét…",
    "sc.empty": "Không có finding nào khớp bộ lọc.",
    "sc.generated": "Quét xong trong {ms} ms",

    "lg.filter_ph": "Lọc — ví dụ: ERROR, Kondate, timeout",
    "lg.follow": "theo dõi", "lg.pause": "tạm dừng", "lg.resume": "tiếp tục",
    "lg.connecting": "đang kết nối…",
    "lg.errs": "{n} lỗi", "lg.warns": "{n} cảnh báo", "lg.lines": "{n} dòng",

    "set.groups.model": "Model & provider", "set.groups.github": "GitHub app",
    "set.groups.openai": "Endpoint OpenAI", "set.groups.review": "Pipeline review",
    "set.groups.skills": "Skills",
    "set.note_restart": "chỉnh sửa ghi vào repo_memory/dashboard_overrides.toml · áp dụng cho request mới",
    "set.loading": "Đang tải cài đặt…", "empty.settings": "Không có cài đặt nào.",
    "err.settings": "Không tải được cài đặt",
    "err.generic": "Có lỗi xảy ra", "empty.generic": "Chưa có dữ liệu.",
    "set.edit": "Sửa", "set.save": "Lưu", "set.cancel": "Hủy",
    "set.saved": "Đã lưu — {key}", "set.save_fail": "Lưu thất bại",
    "set.rejected": "Bị từ chối: {keys}", "set.overridden": "ghi đè",
    "set.save_changes": "Lưu thay đổi", "set.discard": "Bỏ thay đổi",
    "set.unsaved": "{n} chưa lưu", "set.overrides": "{n} ghi đè",
    "set.sub.chunking": "Chunking", "set.sub.business": "Pass business-logic",
    "set.sub.verification": "Xác minh findings", "set.sub.learnings": "Learnings",
    "set.sub.output": "Output & đăng",
    "llm.title": "Kết nối LLM",
    "llm.note": "endpoint gateway & API key — key lưu trong settings_prod/.secrets.toml",
    "llm.key_hint": "API key gateway LLM — lưu trong file secrets, không hiển thị",
    "llm.key_set": "••••{hint} (đã đặt — để trống để giữ nguyên)",
    "llm.key_unset": "chưa đặt",
    "llm.src_env": "key từ biến môi trường",
    "llm.clear_key": "Xóa key",
    "llm.saved": "Đã lưu cấu hình LLM", "llm.cleared": "Đã xóa API key",
    "llm.no_change": "Không có thay đổi để lưu",

    "rv.inbox": "Hộp thư PR", "rv.inbox.note": "mỗi PR một dòng — gộp sự kiện và lịch sử chạy",
    "rv.paused": "đã pause", "tip.paused": "Auto-review đang tạm dừng — {by} lúc {when} — /resume để bật lại",
    "rv.raw": "Luồng sự kiện thô", "rv.raw.note": "{n} sự kiện",
    "empty.inbox": "Chưa có review nào — dòng hộp thư xuất hiện khi dịch vụ ghi nhận hoạt động PR.",
    "empty.inbox_filter": "Không có dòng hộp thư nào khớp bộ lọc hiện tại.",
    "empty.open_stream": "Mở Luồng log trực tiếp",
    "rv.outcome": "Kết quả", "rv.outcome.all": "Tất cả kết quả",
    "rv.outcome.success": "Thành công", "rv.outcome.failure": "Thất bại",
    "rv.repo.all": "Tất cả repo", "rv.repo.filter": "Lọc theo repository",
    "th.last": "Gần nhất", "th.findings": "Findings",
    "st.reviewing": "đang review", "st.done": "xong", "st.failed": "lỗi",
    "rv.open_gh": "Mở trên GitHub", "rv.back": "Tất cả review",
    "rv.detail.note": "metadata PR, findings & diff — lịch sử chạy và timeline bên dưới",
    "rv.runs": "Lịch sử chạy", "rv.timeline": "Timeline sự kiện",
    "rv.summary": "{runs} lần chạy · {events} sự kiện",
    "empty.runs": "Chưa có lần chạy nào được ghi cho PR này.",
    "empty.runs.hint": "Bản ghi run được thêm sau mỗi lần /review hoàn tất.",
    "empty.pr_events": "Chưa có sự kiện nào cho PR này.",
    "empty.pr_events.hint": "Sự kiện xuất hiện khi dịch vụ ghi nhận hoạt động của PR này.",
    "fnd.copy": "Sao chép file:dòng + tiêu đề", "fnd.copied": "Đã sao chép finding",
    "fnd.copy_fail": "Sao chép thất bại — clipboard không khả dụng", "fnd.open_file": "Mở file này trên GitHub",
    "tip.pr_num": "Số pull request đọc từ api_url của webhook",
    "tip.run_outcome": "Kết quả gần nhất được ghi cho lần chạy này",
    "tip.run_findings": "Findings phát ra, chia theo mức độ",
    "tip.run_model": "Model đã tạo review",
    "tip.run_error": "Chi tiết lỗi khi lần chạy thất bại",
    "tip.retrigger": "Xếp một /review mới cho PR này — gộp nếu đang chạy",
    "th.outcome": "Kết quả", "th.trigger": "Trigger", "th.model": "Model", "th.error": "Lỗi",
    "th.sev": "P1/P2/P3", "th.score": "Điểm",
    "rv.fnd.none": "Lần chạy này chưa ghi nhận finding nào.",
    "rv.findings.title": "Findings", "rv.findings.note": "từ lần chạy hoàn tất gần nhất",
    "rv.findings.latest": "lần chạy gần nhất", "rv.findings.pending": "Findings sẽ xuất hiện ở đây khi review hoàn tất.",
    "rv.findings.count": "{n} findings", "rv.findings.clean": "Không có finding — review lần này sạch.",
    "rv.hist.title": "Lịch sử", "rv.hist.note": "các lần chạy & timeline sự kiện",
    "rv.pr.meta_err": "Không có metadata PR — endpoint /pr chưa tồn tại hoặc trả về lỗi.",
    "rv.state.open": "đang mở", "rv.state.merged": "đã merge", "rv.state.closed": "đã đóng", "rv.state.other": "không rõ",
    "rv.pr.author": "Tác giả", "rv.pr.base": "ref gốc", "rv.pr.head": "ref head",
    "rv.stat.additions": "dòng thêm", "rv.stat.deletions": "dòng xóa", "rv.stat.files": "file thay đổi",
    "rv.files.title": "File thay đổi", "rv.files.note": "{n} file", "rv.files.toggle": "Hiện / ẩn patch",
    "rv.files.none": "Không có dữ liệu file — endpoint /pr chưa có hoặc diff rỗng.",
    "rv.files.patch_unavailable": "không có patch (quá lớn)",
    "rv.files.show_all": "Hiện tất cả {n} dòng", "rv.files.more": "…và {n} file khác",
    "rv.files.expand_all": "Mở tất cả", "rv.files.collapse_all": "Thu tất cả",
    "tip.files_expand": "Mở diff của mọi file đã đổi", "tip.files_collapse": "Thu gọn diff của mọi file",
    "diff.st.added": "thêm mới", "diff.st.modified": "đã sửa", "diff.st.deleted": "đã xóa", "diff.st.renamed": "đổi tên",
    "fnd.details": "Chi tiết", "fnd.reasoning": "Lập luận", "fnd.suggestion": "Gợi ý",
    "fnd.confidence": "Độ tin cậy",
    "fnd.copy_prompt": "Sao chép thành prompt sửa lỗi", "fnd.copied_prompt": "Đã sao chép fix prompt",
    "rv.score": "Sẵn sàng merge {score}/5",
    "tip.score": "Điểm review mới nhất — độ sẵn sàng merge trên thang 5",
    "art.title": "Artifact review", "art.note": "báo cáo deterministic từ lần chạy gần nhất",
    "art.verdict.approve": "Duyệt", "art.verdict.approve_comments": "Duyệt kèm nhận xét",
    "art.verdict.changes_suggested": "Nên chỉnh sửa", "art.verdict.request_changes": "Yêu cầu chỉnh sửa",
    "art.verdict.none": "Chưa có verdict", "art.verdict.partial": "Chưa đầy đủ — verification chưa xong",
    "art.merge": "Sẵn sàng merge", "art.findings": "{n} findings trong {f} file",
    "art.clean": "Không có finding — review lần này sạch.",
    "art.unver": "Không kiểm chứng được từ diff", "art.unver.note": "{n} findings không neo được vào dòng diff — cần cân nhắc kỹ hơn.",
    "art.outdated": "head đã đổi kể từ lần chạy này", "art.outdated.note": "Artifact cho {sha}; head PR hiện tại là {head}. Findings có thể đã cũ — cân nhắc retrigger.",
    "art.moved": "head đã đổi kể từ lần chạy này — không file nào có finding bị đụng, findings không bị ảnh hưởng.",
    "art.no_run": "Chưa có lần chạy review hoàn tất — artifact xuất hiện sau review thành công đầu tiên.",
    "art.failed": "Lần chạy gần nhất thất bại trước khi tạo review.", "art.failed.note": "Run này không có artifact.",
    "art.evidence": "Bằng chứng", "art.latest": "lần chạy gần nhất",
    "art.pick_run": "Chọn lần chạy", "art.export_json": "Xuất JSON",
    "art.copied_json": "Đã sao chép JSON artifact vào clipboard",
    "ov.verdicts": "Verdict gần nhất", "ov.verdicts.note": "review hoàn tất mới nhất mỗi PR",
    "empty.verdicts": "Chưa có review hoàn tất.",
    "rv.triage.title": "Phân tích tĩnh", "rv.triage.note": "{n} mục triage",
    "rv.triage.more": "+{n} mục nữa", "tip.triage": "Findings phân tích tĩnh do reviewer báo cáo",

    "pal.open": "Bảng lệnh", "pal.ph": "Nhập lệnh hoặc tìm kiếm…",
    "pal.empty": "Không có kết quả.", "pal.hint": "↑↓ di chuyển · ↵ chọn · esc đóng",
    "act.refresh": "Tải lại trang hiện tại",
    "act.lang": "Đổi ngôn ngữ (EN ⇄ VI)",
    "act.retrigger_all": "Chạy lại tất cả PR trong hộp thư",
    "act.goto": "Đi tới",
    "kbd.title": "Phím tắt", "kbd.help": "Phím tắt",
    "kbd.help_toggle": "Hiện / ẩn trợ giúp này",
    "kbd.filter_focus": "Đưa con trỏ vào ô lọc của trang này",
    "kbd.tabs": "Nhảy tới một mục (1–7)",
    "kbd.go": "Đi tới mục — nhấn G rồi phím chữ (o r s e b l t)",
    "kbd.inbox_nav": "Hộp thư review — j/k di chuyển, Enter mở PR",
    "kbd.close": "Đóng lớp phủ trên cùng",

    "an.title": "Phân tích review", "an.note": "tổng hợp các lần chạy review",
    "an.reviews": "Review", "an.success": "Tỷ lệ thành công", "an.avg_dur": "Thời lượng TB",
    "an.findings": "Findings theo mức độ", "an.per_day": "Review mỗi ngày",
    "an.findings_none": "Chưa có finding nào được ghi.",
    "an.top_repos": "Repo được review nhiều nhất", "an.models": "Model đã dùng",

    "stats.findings": "Findings", "stats.trend": "Findings mỗi ngày",
    "stats.by_file": "Findings theo file", "stats.by_file.note": "file bị gắn cờ nhiều nhất",
    "stats.per_repo": "Theo repository", "stats.per_model": "Theo model",
    "stats.commands": "Lệnh", "stats.outcomes": "Kết quả",
    "stats.top_errors": "Lỗi thường gặp", "stats.count": "Số lượng",
    "stats.calls": "Lượt gọi", "stats.failures": "Thất bại",
    "stats.empty": "Chưa có dữ liệu phân tích.",
    "err.stats": "Không tải được dữ liệu phân tích",
    "th.p0": "P0", "th.p2": "P2", "th.p3": "P3",
    "tip.stats_by_file": "File có nhiều findings nhất — mức độ nặng nhất đã gặp",
    "tip.stats_trend": "Findings phát ra mỗi ngày",
    "tip.stats_repo": "Tổng hợp theo repository",
    "tip.stats_model": "Tổng hợp theo model",
    "stats.all_findings": "Tất cả findings", "stats.all_findings.note": "mọi finding đã ghi trên các lần chạy",
    "stats.fnd_filter_ph": "Lọc findings…", "stats.fnd_filter_aria": "Lọc findings",
    "stats.sev_all": "Tất cả", "stats.export_csv": "Xuất CSV",
    "stats.verdict_dist.note": "verdict mới nhất mỗi PR",
    "stats.fnd_showing": "hiển thị {shown} đầu trong {total}",
    "pg.prev": "← Trước", "pg.next": "Sau →",
    "pg.info": "{from}–{to} trong {total}", "pg.aria": "Trang bảng",
    "stats.per_author": "Theo tác giả", "tip.stats_author": "Tổng hợp theo tác giả PR",
    "stats.author_none": "Chưa có dữ liệu tác giả — các lần chạy cũ không ghi nhận author.",
    "stats.resolution": "PR resolution", "tip.stats_resolution": "PR đã merge/đóng được ghép với review gần nhất",
    "stats.outdated": "Tỷ lệ findings đã xử lý",
    "stats.merged": "Đã merge", "stats.closed": "Đã đóng",
    "stats.findings_at_close": "Findings ở review cuối", "stats.score_at_close": "Điểm TB",
    "stats.memory": "Bộ nhớ repo", "stats.memory.note": "{n} repo · learning mới nhất trước",
    "stats.memory.empty": "Chưa có learning nào được ghi.",
    "stats.memory.count": "{n} learning", "stats.memory.fb": "Kết quả feedback",
    "empty.all_findings": "Chưa có finding nào được ghi.", "empty.fnd_filter": "Không có finding nào khớp bộ lọc hiện tại.",
    "err.findings": "Không tải được findings",
    "stats.failed": "thất bại",

    "chart.empty": "Chưa có dữ liệu.", "chart.show_table": "Xem bảng",
    "tk.title": "Mức dùng token", "tk.note": "{n} lần chạy có dữ liệu usage",
    "tk.total": "Tổng token", "tk.prompt": "Token prompt",
    "tk.completion": "Token completion", "tk.cache_read": "Cache đọc",
    "tk.cache_write": "Cache ghi", "tk.prompt_other": "Prompt chưa cache",
    "tk.cost": "Chi phí", "tk.cache_hit": "Tỷ lệ cache hit",
    "tk.per_day": "Token mỗi ngày", "tk.per_model": "Token theo model",
    "tk.mix": "Cơ cấu token", "tk.runs": "{n} lần chạy",
    "tk.delta_tip": "so với 7 ngày trước",

    "ev.run": "Chạy eval", "ev.running": "Đang chạy…",
    "ev.busy": "Đang có một lần chạy eval",
    "ev.job": "Job eval {id} — {status}",
    "err.eval_run": "Không khởi động được eval",
    "toast.eval_started": "Đã bắt đầu eval — job {id}",

    "tip.uptime": "Thời gian chạy kể từ khi tiến trình dịch vụ khởi động",
    "tip.queue": "PR đang trong hàng đợi dispatch (đang chạy + rerun chờ)",
    "tip.in_review": "Các review đang chạy cộng thêm lượt chạy lại trong hàng đợi dispatch",
    "tip.breakers": "Các model đang trong thời gian cooldown circuit-open sau lỗi",
    "tip.errors": "Số dòng ERROR/CRITICAL trong phần cuối log dịch vụ",
    "tip.breaker_open": "Circuit mở: model đang cooldown sau lỗi; tự thử lại sau",
    "tip.breaker_closed": "Circuit đóng: model hoạt động bình thường",
    "tip.breaker_kind": "server = lỗi 5xx/timeout của provider, quota = hết quota rate-limit",
    "tip.chain_primary": "Model chính — lựa chọn đầu tiên cho mọi lời gọi LLM",
    "tip.chain_fallback": "Fallback {n} — dùng khi các model trước đó lỗi",
    "tip.recall_col": "Tỷ lệ bug true-positive đã gieo mà reviewer bắt được",
    "tip.p1_col": "Bug P1 bắt được / tổng số đã gieo",
    "tip.fp_col": "Findings false-positive phát ra",
    "tip.judge_col": "Điểm judge LLM, thang 5",
    "tip.duration_col": "Thời lượng chạy eval tính theo giờ đồng hồ",
    "tip.delta_col": "Thay đổi so với lần chạy được ghi trước đó",
    "tip.best": "Recall cao nhất trong các lần chạy đã ghi",
    "tip.spec_suite": "Spec suite eval — các case có cấu trúc chạy bởi evals/runner.py",
    "lvl.title.INFO": "Log thông tin",
    "lvl.title.WARNING": "Có dấu hiệu suy giảm nhưng đã phục hồi hoặc được chấp nhận",
    "lvl.title.ERROR": "Thao tác thất bại — xem tab Luồng log",
    "lvl.title.CRITICAL": "Lỗi nghiêm trọng — xem tab Luồng log",
    "set.hint.fallback": "Giá trị cấu hình",

    "nav.tip.overview": "Sức khỏe dịch vụ, hàng đợi, circuit",
    "nav.tip.reviews": "Hộp thư review, lịch sử chạy, sự kiện thô",
    "nav.tip.stats": "Thống kê review tổng hợp & phân tích chi tiết",
    "nav.tip.eval": "Lịch sử eval & thống kê verifier",
    "nav.tip.benchmark": "So sánh các lần chạy benchmark",
    "nav.tip.wiki": "Wiki repository — cấu trúc, ngôn ngữ, README",
    "nav.tip.scan": "Quét tĩnh codebase — rule, mức độ, vị trí",
    "nav.tip.logs": "Log dịch vụ trực tiếp",
    "nav.tip.settings": "Cấu hình hiệu lực — key cho phép ghi sẽ lưu thành override",
    "conn.tip": "Xanh = API truy cập được, đỏ = không truy cập được",
    "clock.tip": "Giờ máy chủ cục bộ",
    "aria.sections": "Các mục", "aria.lang": "Ngôn ngữ",
    "rv.filter_aria": "Lọc review", "lg.filter_aria": "Lọc log",
    "tip.log_filter": "Lọc chuỗi con không phân biệt hoa thường trên buffer hiển thị",
    "tip.autoscroll": "Tự cuộn tới dòng mới nhất",
    "tip.log_pause": "Tạm dừng/tiếp tục render — stream vẫn đệm tiếp",

    "set.hint.model": "Model LLM chính dùng cho các lời gọi review",
    "set.hint.fallback_models": "Danh sách model fallback theo thứ tự khi model trước lỗi",
    "set.hint.model_weak": "Model rẻ hơn dùng cho các tác vụ nhẹ",
    "set.hint.ai_timeout": "Timeout mỗi lời gọi LLM (giây); model free-tier cần ~300",
    "set.hint.http_request_timeout": "Timeout HTTP cho các request API đi ra ngoài",
    "set.hint.num_retries": "Số lần retry mỗi lời gọi LLM lỗi trước khi fallback",
    "set.hint.retry_same_model_on_timeout": "Retry cùng model sau khi timeout",
    "set.hint.retry_same_model_on_length": "Retry cùng model sau lỗi độ dài",
    "set.hint.response_language": "Ngôn ngữ dùng cho output review",
    "set.hint.log_level": "Mức log tối thiểu dịch vụ phát ra",
    "set.hint.max_output_tokens": "Số token tối đa yêu cầu cho mỗi response LLM",
    "set.hint.deployment_type": "Chế độ tích hợp GitHub: app hoặc actions",
    "set.hint.app_id": "GitHub App ID dùng xác thực webhook",
    "set.hint.installation_id": "GitHub App installation ID trên tài khoản đích",
    "set.hint.api_base": "Base URL của endpoint tương thích OpenAI",
    "set.hint.enable_large_pr_chunking": "Chia diff PR quá lớn thành nhiều chunk để review",
    "set.hint.max_number_of_calls": "Số lời gọi LLM tối đa cho mỗi lần review",
    "set.hint.semantic_chunking": "Gộp các hunk diff theo ngữ nghĩa trước khi review",
    "set.hint.chunk_prior_findings_summary": "Tóm tắt findings trước đó khi chia chunk",
    "set.hint.business_logic_pass_enabled": "Bật thêm pass kiểm tra hồi quy business-logic",
    "set.hint.business_logic_pass_model": "Model dùng cho pass business-logic",
    "set.hint.business_logic_pass_timeout_seconds": "Timeout cho pass business-logic",
    "set.hint.business_logic_pass_repo_context_max_chars": "Số ký tự repo context tối đa cho pass",
    "set.hint.business_logic_pass_max_chunks": "Số chunk tối đa pass business-logic review",
    "set.hint.finding_verification_enabled": "Xác minh findings trước khi publish",
    "set.hint.finding_verification_batch_size": "Số findings xác minh mỗi batch",
    "set.hint.finding_verification_timeout_seconds": "Timeout mỗi batch xác minh",
    "set.hint.finding_verification_total_timeout_seconds": "Tổng timeout cho việc xác minh",
    "set.hint.learnings_enabled": "Ghi nhận learnings của repo và đưa vào review",
    "set.hint.learnings_max_chars": "Số ký tự learnings tối đa đưa vào mỗi review",
    "set.hint.inline_key_issues": "Đăng các vấn đề chính thành comment inline trên PR",
    "set.hint.persistent_inline_comments": "Giữ comment inline qua các lần review",
    "set.hint.num_max_findings": "Số findings tối đa báo cáo mỗi review",
    "set.hint.enable_review_skip": "Bỏ qua review khi diff quá đơn giản",
    "set.hint.final_update_message": "Nội dung đăng khi review hoàn tất",
    "set.hint.enable_intro_text": "Đăng comment giới thiệu trên PR",
    "set.hint.enable_help_text": "Đăng comment hướng dẫn sử dụng trên PR",
    "set.hint.enable_review_coverage_footer": "Thêm footer coverage vào review",
    "set.hint.require_risk_assessment": "Yêu cầu đánh giá rủi ro trong review",
    "set.hint.require_merge_recommendation": "Yêu cầu khuyến nghị merge",
    "set.hint.require_failure_modes": "Yêu cầu liệt kê failure modes trong review",
    "set.hint.review_dimensions_enabled": "Bật các kiểm tra theo từng dimension",
    "set.hint.enabled": "Bật nhóm tính năng này",
    "set.hint.paths": "Đường dẫn/glob mà tính năng này áp dụng",
    "set.hint.max_skills_tokens": "Ngân sách token cho skills context",
  },
};

let lang = "en";
try { lang = localStorage.getItem("ui_lang") || "en"; } catch (e) { /* private mode */ }
if (!I18N[lang]) lang = "en";

const t = (k, vars) => {
  let s = (I18N[lang] && I18N[lang][k]) || I18N.en[k] || k;
  if (vars) for (const [a, b] of Object.entries(vars))
    s = s.split("{" + a + "}").join(String(b));
  return s;
};

function applyChrome() {
  document.querySelectorAll("[data-i18n]").forEach(el => {
    el.textContent = t(el.dataset.i18n);
  });
  document.querySelectorAll("[data-i18n-title]").forEach(el => {
    el.title = t(el.dataset.i18nTitle);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach(el => {
    el.setAttribute("aria-label", t(el.dataset.i18nAria));
  });
  const sel = $("#lang");
  if (sel && sel.value !== lang) sel.value = lang;
}
$("#lang").addEventListener("change", (e) => {
  lang = e.target.value;
  try { localStorage.setItem("ui_lang", lang); } catch (err) { /* ignore */ }
  applyChrome();
  route();
});

let sse = null, sseAlive = false, pollTimer = null, clockTimer = null, tickTimer = null;

/* Poll only while the tab is visible; the armed loader fires once on focus. */
let _resumePoll = null;
function pollEvery(fn, ms) {
  _resumePoll = fn;
  return setInterval(() => { if (!document.hidden) fn(); }, ms);
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && _resumePoll) _resumePoll();
});

/* Native-tooltip text for log levels, localized via the dictionary. */
const lvlTitle = (level) => {
  const key = "lvl.title." + level;
  return I18N.en[key] ? t(key) : "";
};

/* ---------- utils ---------- */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtNum = (n) => n == null ? "—" : Number(n).toLocaleString();
const fmtPct = (n) => n == null ? "—" : (n <= 1 ? (n * 100).toFixed(0) : n.toFixed(0)) + "%";
const fmtDelta = (d) => d == null ? "—" :
  (d > 0 ? "+" : "") + (d * 100).toFixed(1) + "%";
const fmtDur = (s) => {
  if (s == null) return "—";
  s = Number(s);
  if (s < 60) return s.toFixed(0) + "s";
  if (s < 3600) return (s / 60).toFixed(1) + "m";
  return (s / 3600).toFixed(1) + "h";
};
const fmtBytes = (b) => b == null ? "—" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";
const fmtClock = (ts) => ts ? new Date(ts * 1000).toLocaleTimeString([], { hour12: false }) : "—";
const fmtVal = (v) => {
  if (v == null) return '<span class="faint">—</span>';
  if (Array.isArray(v)) return esc(v.map(x => String(x)).join(", ")) || '<span class="faint">—</span>';
  if (typeof v === "object") return `<span class="mono" style="font-size:11px">${esc(JSON.stringify(v))}</span>`;
  if (typeof v === "boolean") return `<span class="st ${v ? "st-run" : "st-idle"}">${v ? "true" : "false"}</span>`;
  return esc(String(v));
};

async function api(path) {
  const r = await fetch(API + path, { headers: { Accept: "application/json" } });
  if (!r.ok) throw new Error(path + " → HTTP " + r.status);
  return r.json();
}

function toast(msg, kind = "ok") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .25s"; setTimeout(() => el.remove(), 260); }, 3600);
}

function setConn(state) {
  const pill = $("#conn");
  if (!pill) return;
  pill.className = "conn conn-" + state;
  $("#conn-text").textContent = t(state === "ok" ? "conn.ok" : state === "err" ? "conn.err" : "conn.wait");
}

function head(title, note) {
  return `<div class="page-head"><h1 class="page-title">${title}</h1><span class="page-note">${note || ""}</span></div>`;
}
function panel(title, note, body, right = "") {
  return `<section class="panel"><div class="panel-head">
    <span class="panel-title">${title}</span>
    ${note ? `<span class="panel-note">${note}</span>` : ""}
    <span style="margin-left:auto">${right}</span></div>
    <div class="panel-body">${body}</div></section>`;
}
function skel(rows = 4) {
  return `<div class="skel">${"<div class='sk-row'></div>".repeat(rows)}</div>`;
}
function empty(msg, action = "") {
  return `<div class="empty">${esc(msg)}${action}</div>`;
}
function errBox(msg) {
  return `<div class="err-box">${esc(msg)} <span class="faint">${esc(t("err.retry"))}</span></div>`;
}

/* ---------- charts (hand-rolled SVG, monochrome) ---------- */
const CH_W = 640;
const _num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : null; };
const fmtCompact = (n) => {
  n = Number(n) || 0;
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
  return String(Math.round(n));
};
const fmtCost = (c) => c == null ? "—" :
  "$" + (Math.abs(c) < 0.01 ? Number(c).toFixed(4) : Number(c).toFixed(2));

function _niceMax(v) {
  if (!(v > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
}

/* last `win` points vs the `win` before them; null when either side is empty/zero */
function winDelta(values, win = 7) {
  const v = (values || []).map(x => _num(x) || 0);
  if (v.length < win * 2) return null;
  const recent = v.slice(-win).reduce((a, b) => a + b, 0);
  const prev = v.slice(-win * 2, -win).reduce((a, b) => a + b, 0);
  return prev > 0 ? (recent - prev) / prev : null;
}

const _chartPad = { t: 10, r: 10, b: 20, l: 40 };
function _chartY(max, ih) { return v => _chartPad.t + ih - (v / max) * ih; }
function _chartGrid(max, Y, fmt) {
  return [0, .25, .5, .75, 1].map(f => {
    const v = f * max, y = Y(v);
    return `<line class="ch-grid" x1="${_chartPad.l}" x2="${CH_W - _chartPad.r}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}"/>` +
      `<text class="ch-label" x="${_chartPad.l - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end">${esc(fmt(v))}</text>`;
  }).join("");
}
function _chartXLabels(labels, X, height) {
  const n = labels.length, every = Math.max(1, Math.ceil(n / 8));
  return labels.map((d, i) => (i % every === 0 || i === n - 1)
    ? `<text class="ch-label" x="${X(i).toFixed(1)}" y="${height - 5}" text-anchor="middle">${esc(String(d || "").slice(5))}</text>`
    : "").join("");
}
const _chartEmpty = () => `<div class="chart chart-empty faint">${esc(t("chart.empty"))}</div>`;

/* labels + series [{name?, values, cmp?}] -> area/line SVG. Nulls bridge gaps;
   cmp series render dashed without dots-on-hover clutter. */
function lineChart({ labels = [], series = [], height = 150, fmt = fmtCompact, aria = "" }) {
  const n = labels.length;
  const usable = series.map(s => ({ ...s, vals: (s.values || []).map(_num) }))
    .filter(s => s.vals.some(v => v != null));
  if (!n || !usable.length) return _chartEmpty();
  const pad = _chartPad, iw = CH_W - pad.l - pad.r, ih = height - pad.t - pad.b;
  let max = 0;
  for (const s of usable) for (const v of s.vals) if (v != null && v > max) max = v;
  max = _niceMax(max);
  const Y = _chartY(max, ih), baseY = pad.t + ih;
  const X = i => pad.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const paths = usable.map(s => {
    const known = s.vals.map((v, i) => v == null ? null : [X(i), Y(v)]).filter(Boolean);
    if (!known.length) return "";
    let d;
    if (known.length === 1) {
      const [x, y] = known[0];
      d = `M${x.toFixed(1)} ${y.toFixed(1)} L${(x + 8).toFixed(1)} ${y.toFixed(1)}`;
    } else {
      d = known.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" ");
    }
    const cls = s.cmp ? "ch-cmp" : "ch-main";
    let out = `<path class="${cls}" d="${d}"/>`;
    if (!s.cmp && known.length > 1)
      out += `<path class="ch-area" d="${d} L${known[known.length - 1][0].toFixed(1)} ${baseY} L${known[0][0].toFixed(1)} ${baseY} Z"/>`;
    if (n <= 90) s.vals.forEach((v, i) => {
      if (v == null) return;
      const lbl = `${labels[i] ?? i}: ${fmt(v)}` + (s.name ? ` — ${s.name}` : "");
      out += `<circle class="ch-dot${s.cmp ? " ch-dot-cmp" : ""}" cx="${X(i).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="2.5"><title>${esc(lbl)}</title></circle>`;
    });
    return out;
  }).join("");
  return `<div class="chart" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${CH_W} ${height}" aria-hidden="true">` +
    `${_chartGrid(max, Y, fmt)}<line class="ch-axis" x1="${pad.l}" x2="${CH_W - pad.r}" y1="${baseY}" y2="${baseY}"/>` +
    `${_chartXLabels(labels, X, height)}${paths}</svg></div>`;
}

/* items [{label, value, tip?}] -> vertical or horizontal bar SVG */
function barChart({ items = [], labels = null, values = null, height = 150,
                    fmt = fmtCompact, horizontal = false, aria = "" }) {
  const its = items.length ? items
    : (labels || []).map((label, i) => ({ label, value: _num(values && values[i]), tip: null }));
  const vals = its.map(it => _num(it.value));
  const n = its.length;
  if (!n || !vals.some(v => v != null && v > 0)) return _chartEmpty();
  const max = _niceMax(Math.max(...vals.map(v => v || 0))) || 1;
  const hot = vals.indexOf(Math.max(...vals.map(v => v || 0)));
  const tipOf = (it, v, i) => esc(it.tip || `${it.label ?? i}: ${fmt(v)}`);
  if (horizontal) {
    const labelW = 150, valW = 80;
    const rowH = Math.max(17, Math.min(30, height / n));
    const svgH = Math.ceil(rowH * n) + 4;
    const barX = labelW, barMax = CH_W - labelW - valW - 8;
    const rows = its.map((it, i) => {
      const v = vals[i] || 0, cy = 4 + i * rowH + rowH / 2;
      const lbl = String(it.label ?? "");
      const short = lbl.length > 26 ? lbl.slice(0, 25) + "…" : lbl;
      const w = Math.max(2, (v / max) * barMax);
      return `<text class="ch-hlabel" x="0" y="${(cy + 4).toFixed(1)}"><title>${esc(lbl)}</title>${esc(short)}</text>` +
        `<rect class="ch-bar${i === hot ? " hot" : ""}" x="${barX}" y="${(cy - 5).toFixed(1)}" width="${w.toFixed(1)}" height="10" rx="1"><title>${tipOf(it, v, i)}</title></rect>` +
        `<text class="ch-hval" x="${CH_W - 4}" y="${(cy + 4).toFixed(1)}" text-anchor="end">${esc(fmt(v))}</text>`;
    }).join("");
    return `<div class="chart" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${CH_W} ${svgH}" aria-hidden="true">${rows}</svg></div>`;
  }
  const pad = _chartPad, iw = CH_W - pad.l - pad.r, ih = height - pad.t - pad.b;
  const Y = _chartY(max, ih), baseY = pad.t + ih;
  const slot = iw / n, bw = Math.min(30, slot * 0.62);
  const X = i => pad.l + slot * i + slot / 2;
  const bars = its.map((it, i) => {
    const v = vals[i] || 0;
    const y = Y(v), h = Math.max(1, baseY - y);
    return `<rect class="ch-bar${i === hot ? " hot" : ""}" x="${(X(i) - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="1"><title>${tipOf(it, v, i)}</title></rect>`;
  }).join("");
  return `<div class="chart" role="img" aria-label="${esc(aria)}"><svg viewBox="0 0 ${CH_W} ${height}" aria-hidden="true">` +
    `${_chartGrid(max, Y, fmt)}<line class="ch-axis" x1="${pad.l}" x2="${CH_W - pad.r}" y1="${baseY}" y2="${baseY}"/>` +
    `${_chartXLabels((labels || its.map(it => it.label)), X, height)}${bars}</svg></div>`;
}

/* segments [{label, value, cls?}] -> SVG donut; cls defaults rotate ch-d0..3 */
function donutChart(segments, opts = {}) {
  const size = opts.size || 128, th = opts.thickness || 13;
  const segs = (segments || []).filter(s => (Number(s.value) || 0) > 0);
  const total = segs.reduce((a, s) => a + Number(s.value), 0);
  if (!segs.length || !(total > 0)) return _chartEmpty();
  const r = (size - th) / 2, c = 2 * Math.PI * r, cx = size / 2;
  let acc = 0;
  const circles = segs.map((s, i) => {
    const len = (Number(s.value) / total) * c;
    const before = acc; acc += len;
    const after = c - acc;
    return `<circle class="ch-seg ${s.cls || "ch-d" + (i % 4)}" cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke-width="${th}" ` +
      `stroke-dasharray="0 ${before.toFixed(2)} ${len.toFixed(2)} ${Math.max(0, after).toFixed(2)}">` +
      `<title>${esc(s.label)}: ${esc(opts.fmt ? opts.fmt(s.value) : fmtNum(s.value))}</title></circle>`;
  }).join("");
  const center = opts.center != null
    ? `<text class="ch-donut-num" x="${cx}" y="${cx + 5}" text-anchor="middle">${esc(opts.center)}</text>` : "";
  return `<svg class="ch-donut" viewBox="0 0 ${size} ${size}" role="img" aria-label="${esc(opts.aria || "")}">` +
    `<g transform="rotate(-90 ${cx} ${cx})">${circles}</g>${center}</svg>`;
}

/* tiny area sparkline for KPI cards */
function sparkline(values, w = 150, h = 30) {
  const vals = (values || []).map(_num).filter(v => v != null);
  if (!vals.length) return "";
  const max = _niceMax(Math.max(...vals, 0));
  const n = vals.length;
  const X = i => n === 1 ? w / 2 : (i / (n - 1)) * w;
  const Y = v => h - 2 - (v / max) * (h - 6);
  const line = vals.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join(" ");
  const area = `${line} L${X(n - 1).toFixed(1)} ${h} L${X(0).toFixed(1)} ${h} Z`;
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" class="ch-spark" aria-hidden="true">` +
    `<path class="ch-area" d="${area}"/><path class="ch-main" d="${line}"/></svg>`;
}

/* KPI card: label, big value, optional ▲/▼ delta vs previous window, sub, sparkline */
function kpiCard({ label, value, delta = null, sub = "", spark = "", tip = "" }) {
  const dHtml = delta == null ? ""
    : `<span class="kpi-d ${delta > 0 ? "up" : delta < 0 ? "down" : "flat"}" title="${esc(t("tk.delta_tip"))}">${delta > 0 ? "▲" : delta < 0 ? "▼" : "•"} ${(Math.abs(delta) * 100).toFixed(1)}%</span>`;
  return `<div class="kpi"${tip ? ` title="${esc(tip)}"` : ""}>
    <span class="kpi-label">${label}</span>
    <span class="kpi-val">${value}</span>
    <span class="kpi-meta">${dHtml}${sub ? `<span class="kpi-sub">${sub}</span>` : ""}</span>
    ${spark ? `<div class="kpi-spark">${spark}</div>` : ""}
  </div>`;
}

/* ---------- token usage (analytics.tokens) ---------- */
function hasTokenData(d) {
  const tk = d && d.tokens;
  return !!(tk && tk.totals && (tk.runs | 0) > 0);
}
function _tokDayVal(r) {
  const tt = _num(r && r.total_tokens);
  return tt != null ? tt : (_num(r && r.prompt_tokens) || 0) + (_num(r && r.completion_tokens) || 0);
}

/* Shared token-usage body: mini stat strip + per-day area + mix donut + per-model bars */
function tokenUsagePanel(tokens) {
  const totals = (tokens && tokens.totals) || {};
  const g = k => _num(totals[k]) || 0;
  const prompt = g("prompt_tokens"), completion = g("completion_tokens");
  const cacheRead = g("cache_read_tokens"), cacheWrite = g("cache_creation_tokens");
  const total = g("total_tokens") || prompt + completion;
  const cost = _num(totals.cost_usd);
  const tkStat = (label, val) =>
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num" style="font-size:20px">${val}</span><span class="s-sub"></span></div>`;
  const mini = `<div class="stats" style="border-bottom:1px solid var(--line)">
    ${tkStat(t("tk.prompt"), fmtCompact(prompt))}
    ${tkStat(t("tk.completion"), fmtCompact(completion))}
    ${tkStat(t("tk.cache_read"), fmtCompact(cacheRead))}
    ${tkStat(t("tk.cache_write"), fmtCompact(cacheWrite))}
    ${cost != null ? tkStat(t("tk.cost"), fmtCost(cost)) : ""}
    ${tokens.cache_hit_rate != null ? tkStat(t("tk.cache_hit"), fmtPct(tokens.cache_hit_rate)) : ""}
    ${tkStat(t("tk.total"), fmtCompact(total))}
  </div>`;

  const pd = Array.isArray(tokens.per_day) ? tokens.per_day : [];
  const dayLabels = pd.map(r => r.date);
  const dayVals = pd.map(_tokDayVal);
  const dayChart = dayLabels.length
    ? lineChart({ labels: dayLabels, series: [{ values: dayVals }], height: 140, fmt: fmtCompact, aria: t("tk.per_day") })
    : `<span class="faint">—</span>`;

  const promptOther = Math.max(0, prompt - cacheRead - cacheWrite);
  const mixSegs = [
    { label: t("tk.cache_read"), value: cacheRead },
    { label: t("tk.prompt_other"), value: promptOther },
    { label: t("tk.completion"), value: completion },
    { label: t("tk.cache_write"), value: cacheWrite },
  ].filter(s => s.value > 0).sort((a, b) => b.value - a.value)
    .map((s, i) => ({ ...s, cls: "ch-d" + (i % 4) }));
  const mixDonut = donutChart(mixSegs, { size: 120, center: fmtCompact(total), fmt: fmtCompact, aria: t("tk.mix") });
  const mixLeg = `<div class="tk-leg-list">${mixSegs.map(s =>
    `<div class="tk-leg"><i class="tk-chip ${s.cls}"></i>${esc(s.label)} <b class="mono">${fmtCompact(s.value)}</b></div>`).join("")}</div>`;

  const modelItems = (Array.isArray(tokens.per_model) ? tokens.per_model : [])
    .map(m => ({
      label: m.model,
      value: _tokDayVal(m),
      tip: `${m.model}: ${fmtNum(_tokDayVal(m))} · ${t("tk.runs", { n: m.runs ?? 0 })}`,
    }))
    .filter(m => m.value > 0)
    .sort((a, b) => b.value - a.value)
    .slice(0, 12);
  const modelChart = modelItems.length
    ? barChart({ items: modelItems, horizontal: true,
        height: Math.min(340, Math.max(120, modelItems.length * 30)),
        fmt: fmtCompact, aria: t("tk.per_model") })
    : `<span class="faint">—</span>`;

  const body = mini +
    `<div class="an-grid">
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.per_day"))}</div>
        ${dayChart}
      </div>
      <div style="padding:10px 0;border-bottom:1px solid var(--line)">
        <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.mix"))}</div>
        <div style="display:flex;gap:18px;align-items:center">${mixDonut}${mixLeg}</div>
      </div>
    </div>` +
    `<div style="padding:10px 0">
      <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("tk.per_model"))}</div>
      ${modelChart}
    </div>`;
  return panel(t("tk.title"), t("tk.note", { n: tokens.runs ?? 0 }), body);
}

/* ---------- router ---------- */
function route() {
  const raw = location.hash.replace("#/", "") || "overview";
  const [pathPart, qs] = raw.split("?");
  const seg = pathPart.split("/");
  let name = seg[0];
  const params = new URLSearchParams(qs || "");
  let detail = null;
  if (name === "reviews" && seg.length >= 3 && seg[seg.length - 1]) {
    const pr = seg[seg.length - 1];
    const repoRaw = seg.slice(1, -1).join("/");
    try { detail = { repo: decodeURIComponent(repoRaw), pr }; }
    catch (e) { detail = { repo: repoRaw, pr }; }
  }
  if (!titles[name]) name = "overview";
  applyChrome();
  document.querySelectorAll(".nav a").forEach(a =>
    a.classList.toggle("active", a.dataset.route === name));
  clearInterval(pollTimer); clearInterval(tickTimer); pollTimer = tickTimer = null;
  clearInterval(_evalJobTimer); _evalJobTimer = null;
  _resumePoll = null;
  closeSSE();
  if (detail) { renderReviewDetail(detail.repo, detail.pr); return; }
  ({ overview: renderOverview, reviews: () => renderReviews(params), stats: renderStatsView,
     eval: renderEval, benchmark: renderBenchmark, wiki: renderWiki, scan: renderScan,
     logs: renderLogs, settings: renderSettings })[name]();
}
window.addEventListener("hashchange", route);

/* ---------- Now ---------- */
async function renderOverview() {
  view.innerHTML = head(t("page.overview"), t("page.overview.note")) +
    `<div class="ov-status">
      <span class="ov-state" id="ov-state"><span class="dot"></span><span id="ov-state-text">—</span></span>
      <span class="ov-sub" id="ov-sub"></span>
    </div>` +
    `<div class="panel"><div class="stats" id="ov-stats">${skel(4)}</div></div>` +
    panel(t("ov.verdicts"), t("ov.verdicts.note"), `<div id="ov-verdicts">${skel(3)}</div>`) +
    panel(t("ov.queue"), t("ov.queue.note"), `<div id="ov-queue">${skel(3)}</div>`) +
    panel(t("ov.breakers"), t("ov.breakers.note"), `<div id="ov-breakers">${skel(4)}</div>`) +
    panel(t("ov.chain"), t("ov.chain.note"), `<div id="ov-chain">${skel(1)}</div>`) +
    panel(t("ov.events"), t("ov.events.note"), `<div id="ov-events">${skel(3)}</div>`);
  pollTimer = pollEvery(loadOverviewData, 10000);
  tickTimer = setInterval(tickElapsed, 1000);
  loadOverviewData();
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
      fetchRuns("?limit=60")]);
    setConn("ok");
    _ovLastOk = Date.now();
    ovPanels().forEach(p => {
      p.classList.remove("stale");
      p.dataset.okTs = String(_ovLastOk);
      p.removeAttribute("title");
    });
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
  el.className = "stats";
  el.innerHTML = [
    [t("stat.in_review"), active, t("stat.reruns", { n: pending }),
      t("tip.in_review")],
    [t("stat.queue"), q.items.length, "", t("tip.queue")],
    [t("stat.breakers_open"), open, t("stat.models", { n: c.models.length }),
      t("tip.breakers")],
    [t("stat.errors"), errs, fmtBytes(ov.log_size),
      t("tip.errors")],
  ].map(([l, v, s, tip]) => `<div class="stat"${tip ? ` title="${esc(tip)}"` : ""}><span class="s-label">${l}</span>
      <span class="s-num ${l === t("stat.errors") && errs ? "bad" : ""}">${v}</span>
      ${s ? `<span class="s-sub">${s}</span>` : ""}</div>`).join("");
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
      <td class="mono faint" style="font-size:11px">${it.v.score.toFixed(1)}/5</td>
      <td class="nowrap faint mono" style="font-size:11px">${it.ts ? esc(fmtClock(it.ts)) : "—"}</td>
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
    ? `<div class="faint" style="font-size:11px;margin-bottom:4px" title="${esc(t("tip.ov_err_bars"))}">${esc(t("ov.err_bars"))}</div>
       <div class="bars" style="height:36px;margin-bottom:12px">${buckets.map((b, i) =>
         `<div class="bar-col" title="${esc(fmtClock(b.ts))}: ${fmtNum(b.count)}"><div class="bar ${i === buckets.length - 1 ? "latest" : ""}" style="height:${Math.max(4, ((b.count || 0) / maxErr) * 100)}%;background:var(--err)"></div></div>`).join("")}</div>`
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
  try { return await api("/runs" + (qs || "?limit=200")); }
  catch (e) { return null; }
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
    return `<span class="mono nowrap" title="${esc(t("tip.run_findings"))}">${f.p1}/${f.p2}/${f.p3}</span>`;
  }
  const n = f ? f.total : evCount;
  return n == null ? '<span class="faint">—</span>' : `<span class="mono">${fmtNum(n)}</span>`;
}

let _rvRepoOptions = [];  // all repos seen in the inbox, for the filter select
let _rvInboxAll = [];     // unfiltered inbox rows (retrigger-all safety)

function rvFilterOpts() {
  return {
    outcome: ($("#rv-outcome") || {}).value || "all",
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
  const html = `<option value="">${esc(t("rv.repo.all"))}</option>` +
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

function renderInbox(rows) {
  const el = $("#rv-inbox"); if (!el) return;
  el.dataset.loaded = "1";
  const note = $("#rv-inbox-note");
  if (note) note.textContent = rows.length > 100
    ? `${t("rv.inbox.note")} — ${t("stats.fnd_showing", { shown: 100, total: rows.length })}`
    : t("rv.inbox.note");
  const filtered = rvFilterOpts().outcome !== "all" || !!rvFilterOpts().repo || !!($("#rv-filter") || {}).value;
  if (!rows.length) { el.innerHTML = empty(filtered ? t("empty.inbox_filter") : t("empty.inbox"),
    `<a class="e-action" href="#/logs">${esc(t("empty.open_stream"))}</a>`); _rvInbox = []; return; }
  _rvInbox = rows;
  el.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.repo")}</th><th>${t("th.pr")}</th><th>${t("th.state")}</th>
      <th title="${esc(t("tip.run_findings"))}">${t("th.findings")}</th>
      <th>${t("th.last")}</th><th></th>
    </tr></thead><tbody>${rows.slice(0, 100).map(g => {
      const latestRun = (g.runs || []).slice().sort((a, b) => runTs(b) - runTs(a))[0] || null;
      const evSt = statusFromEvents(g.events);
      const st = latestRun ? runStatus(latestRun) : evSt.st;
      const f = runFindings(latestRun);
      const evCount = evSt.findings;
      const err = latestRun && latestRun.error;
      const lastTs = Math.max(g.lastTs || 0, latestRun ? runTs(latestRun) : 0);
      const vv = latestVerdicts(g.runs, 1)[0] || null;
      return `<tr>
        <td class="mono nowrap"><a href="${rvHref(g.repo, g.pr)}" title="${esc(g.repo)}">${esc(g.repo)}</a></td>
        <td class="mono nowrap"><a href="${GH_PR_URL(g.repo, g.pr)}" target="_blank" rel="noopener" title="${esc(t("rv.open_gh"))}">#${esc(g.pr)}</a></td>
        <td><span class="st ${stClass(st)}">${esc(stLabel(st))}</span>${err ? ` <span class="faint" title="${esc(err)}">⚠</span>` : ""}${vv ? " " + verdictChipHtml(vv.v) : ""}${pausedBadge(g.repo, g.pr)}</td>
        <td>${findingsCell(f, evCount)}</td>
        <td class="nowrap faint mono" style="font-size:11px">${lastTs ? esc(fmtClock(lastTs)) : "—"}</td>
        <td class="nowrap"><button class="btn btn-ghost btn-sm" title="${esc(t("tip.retrigger"))}" data-repo="${esc(g.repo)}" data-pr="${esc(g.pr)}">${t("btn.retrigger")}</button></td>
      </tr>`;
    }).join("")}</tbody></table>`;
  el.querySelectorAll("[data-repo]").forEach(b => b.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); retrigger(b.dataset.repo, b.dataset.pr, b); });
  // The 20s poll rebuilds innerHTML — restore the j/k cursor if it still fits.
  if (_rvFocus >= 0) {
    const trs = el.querySelectorAll("tbody tr");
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
function rvMoveFocus(delta) {
  const rows = rvInboxRows();
  if (!rows.length) { _rvFocus = -1; return; }
  _rvFocus = delta > 0 ? Math.min(rows.length - 1, _rvFocus + 1)
                       : Math.max(-1, _rvFocus - 1);
  rows.forEach((r, i) => r.classList.toggle("row-focus", i === _rvFocus));
  if (_rvFocus >= 0) rows[_rvFocus].scrollIntoView({ block: "nearest" });
}
function rvOpenFocused() {
  const rows = rvInboxRows();
  if (_rvFocus < 0 || _rvFocus >= rows.length) return;
  const a = rows[_rvFocus].querySelector("td a");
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
    `<div class="toolbar">
      <input id="rv-filter" type="search" placeholder="${esc(t("rv.filter_ph"))}" value="${esc(q)}" aria-label="${esc(t("rv.filter_aria"))}">
      <select id="rv-outcome" class="fchip-sel" aria-label="${esc(t("rv.outcome"))}" title="${esc(t("rv.outcome"))}">
        ${["all", "success", "failure"].map(o =>
          `<option value="${o}"${o === outcome ? " selected" : ""}>${esc(t("rv.outcome." + o))}</option>`).join("")}
      </select>
      <select id="rv-repo" class="fchip-sel" aria-label="${esc(t("rv.repo.filter"))}" title="${esc(t("rv.repo.filter"))}">
        <option value="">${esc(t("rv.repo.all"))}</option>
        ${repo ? `<option value="${esc(repo)}" selected>${esc(repo)}</option>` : ""}
      </select>
      <span class="t-meta" id="rv-counts"></span>
      <button class="btn btn-ghost btn-sm" id="rv-refresh">${t("btn.reload")}</button>
    </div>
    <div class="panel"><div class="panel-head">
      <span class="panel-title">${t("rv.inbox")}</span>
      <span class="panel-note" id="rv-inbox-note"></span>
    </div><div id="rv-inbox">${skel(4)}</div></div>
    <details class="raw-feed"><summary>
      <span class="panel-title">${t("rv.raw")}</span>
      <span class="panel-note" id="rv-raw-note"></span>
    </summary><div id="rv-table">${skel(4)}</div></details>`;
  $("#rv-refresh").onclick = loadReviews;
  $("#rv-filter").oninput = () => {
    rvSyncHash();
    applyRvFilter();
    renderInbox(buildInbox($("#rv-filter").value));
  };
  $("#rv-outcome").onchange = () => {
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
  const runs = await fetchRuns("?limit=200");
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

/* ---------- Review detail ---------- */
const _openFindings = new Set();  // survives the 20s detail re-poll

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
    `<div class="toolbar">
      <a class="btn btn-ghost btn-sm" href="#/reviews">← ${t("rv.back")}</a>
      <button class="btn btn-ghost btn-sm" id="rvd-refresh">${t("btn.reload")}</button>
    </div>
    <div id="rvd-head">${skel(2)}</div>
    <div id="rvd-artifact"></div>
    <div class="panel"><div class="panel-head">
      <span class="panel-title">${t("rv.findings.title")}</span>
      <span class="panel-note" id="rvd-fnd-note"></span>
    </div><div id="rvd-findings">${skel(3)}</div></div>
    <div id="rvd-triage"></div>
    <div class="panel"><div class="panel-head">
      <span class="panel-title">${t("rv.files.title")}</span>
      <span class="panel-note" id="rvd-files-note"></span>
      <span class="panel-actions">
        <button class="btn btn-ghost btn-sm" id="rvd-files-expand" title="${esc(t("tip.files_expand"))}">${t("rv.files.expand_all")}</button>
        <button class="btn btn-ghost btn-sm" id="rvd-files-collapse" title="${esc(t("tip.files_collapse"))}">${t("rv.files.collapse_all")}</button>
      </span>
    </div><div id="rvd-files">${skel(3)}</div></div>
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
  $("#rvd-refresh").onclick = () => loadReviewDetail(repo, pr);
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

function renderPrHead(prd, repo, pr, score, authorFb) {
  const el = $("#rvd-head");
  if (!el) return;
  const meta = prd && prd.meta && typeof prd.meta === "object" ? prd.meta : null;
  const ghBtn = `<a class="btn btn-sm" href="${GH_PR_URL(repo, pr)}" target="_blank" rel="noopener">${t("rv.open_gh")}</a>`;
  const scoreChip = score == null ? "" :
    `<span class="sev score ${score >= 4 ? "ok" : score >= 3 ? "mid" : "bad"}" title="${esc(t("tip.score"))}">${esc(t("rv.score", { score: score.toFixed(1) }))}</span>`;
  if (!meta) {
    const segs = [`<span class="faint">${esc(t("rv.pr.meta_err"))}</span>`];
    if (authorFb)
      segs.push(`<span title="${esc(t("rv.pr.author"))}">${esc(t("rv.pr.author"))}: <b>${esc(authorFb)}</b></span>`);
    el.innerHTML = `<div class="panel"><div class="pr-head">
      <div class="pr-title mono">${esc(repo)} <span class="faint">#${esc(pr)}</span>${scoreChip}${pausedBadge(repo, pr)}</div>
      <div class="pr-meta">${segs.join("")}</div>
      <div style="margin-top:10px">${ghBtn}</div>
    </div></div>`;
    return;
  }
  const state = String(meta.state || "").toLowerCase();
  const stKey = { open: "rv.state.open", merged: "rv.state.merged", closed: "rv.state.closed" }[state] || "rv.state.other";
  const stCls = state === "open" ? "st-run" : state === "merged" ? "st-info"
    : state === "closed" ? "st-err" : "st-idle";
  const seg = [];
  const user = (meta.user && typeof meta.user === "object" ? (meta.user.login || meta.user.name || "") : meta.user) || authorFb || "";
  if (user) seg.push(`<span title="${esc(t("rv.pr.author"))}">${esc(t("rv.pr.author"))}: <b>${esc(user)}</b></span>`);
  if (meta.additions != null)
    seg.push(`<span title="${esc(t("rv.stat.additions"))}"><span class="pr-add">+${fmtNum(meta.additions)}</span></span>`);
  if (meta.deletions != null)
    seg.push(`<span title="${esc(t("rv.stat.deletions"))}"><span class="pr-del">-${fmtNum(meta.deletions)}</span></span>`);
  if (meta.changed_files != null)
    seg.push(`<span title="${esc(t("rv.stat.files"))}">${fmtNum(meta.changed_files)} ${esc(t("rv.stat.files"))}</span>`);
  const refs = [meta.base_ref, meta.head_ref].filter(Boolean).map(String);
  if (refs.length)
    seg.push(`<span class="pr-refs" title="${esc(t("rv.pr.base"))} → ${esc(t("rv.pr.head"))}">${esc(refs.join(" → "))}</span>`);
  el.innerHTML = `<div class="panel"><div class="pr-head">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      <span class="pr-title">${esc(meta.title || `${repo} #${pr}`)}</span>
      <span class="st ${stCls} pr-st">${esc(t(stKey))}</span>${scoreChip}${pausedBadge(repo, pr)}
    </div>
    ${seg.length ? `<div class="pr-meta">${seg.join("")}</div>` : ""}
    <div style="margin-top:10px">${ghBtn}</div>
  </div></div>`;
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
  return `<span class="vchip${v.key === "request_changes" ? " req" : ""}" title="${esc(t("tip.score"))}${scoreTip}">${esc(t("art.verdict." + v.key))}</span>`;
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

/* ---------- Diff browser ---------- */

const _openDiffFiles = new Set();  // repo|pr|filename — survives the 20s re-poll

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

function diffLineHtml(r) {
  if (r.t === "h") {
    const label = r.sec ? `${r.text} ${r.sec}` : r.text;
    return `<div class="diff-hunk-row" title="${esc(r.text)}"><span class="dl-hunk-txt">${esc(label)}</span></div>`;
  }
  if (r.t === "m" || r.t === "x")
    return `<div class="diff-line diff-ctx"><span class="dl-old"></span><span class="dl-new"></span><span class="dl-sign"></span><span class="dl-txt">${esc(r.text)}</span></div>`;
  const cls = r.t === "a" ? "diff-add" : r.t === "d" ? "diff-del" : "diff-ctx";
  const sign = r.t === "a" ? "+" : r.t === "d" ? "−" : "";
  return `<div class="diff-line ${cls}"><span class="dl-old">${r.old ?? ""}</span><span class="dl-new">${r.new ?? ""}</span><span class="dl-sign">${sign}</span><span class="dl-txt">${esc(r.text) || " "}</span></div>`;
}

const DIFF_LINE_CAP = 400;
function mountDiffBody(body, patch) {
  if (!patch) {
    body.innerHTML = `<div class="faint" style="padding:10px 16px;font-size:12px">${esc(t("rv.files.patch_unavailable"))}</div>`;
    return;
  }
  const rows = parsePatchRows(patch);
  const paint = (rs) => { body.innerHTML = `<div class="diff-lines">${rs.map(diffLineHtml).join("")}</div>`; };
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
  return `<div class="diff-file" data-idx="${i}">
    <div class="diff-file-head" role="button" tabindex="0" title="${esc(t("rv.files.toggle"))}">
      <span class="diff-chev">▸</span>
      <span class="diff-st ${stCls}"${stKey ? ` title="${esc(t(stKey))}"` : ""}>${esc(st || "?")}</span>
      <span class="diff-name">${diffNameHtml(f.filename)}</span>
      <span class="diff-nums"><span class="pr-add">+${fmtNum(f.additions)}</span> <span class="pr-del">-${fmtNum(f.deletions)}</span></span>
    </div>
    <div class="diff-body" hidden></div>
  </div>`;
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
  el.innerHTML = shown.map(diffFileRow).join("") +
    (files.length > shown.length
      ? `<div class="faint" style="padding:8px 16px;font-size:12px">${esc(t("rv.files.more", { n: files.length - shown.length }))}</div>`
      : "");
  el.querySelectorAll(".diff-file").forEach((row, i) => {
    const f = shown[i];
    if (!f) return;
    const head = row.querySelector(".diff-file-head");
    const body = row.querySelector(".diff-body");
    const key = repo + "|" + pr + "|" + f.filename;
    const open = () => {
      body.hidden = false;
      row.classList.add("open");
      if (!body.dataset.rendered) { mountDiffBody(body, f.patch); body.dataset.rendered = "1"; }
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
    };
    if (_openDiffFiles.has(key) && body.hidden) open();
  });
}

async function loadReviewDetail(repo, pr) {
  const [a, runs, prd, paused] = await Promise.all([
    api("/activity").catch(() => null),
    fetchRuns(`?repo=${encodeURIComponent(repo)}&pr=${encodeURIComponent(pr)}&limit=100`),
    api(`/pr?repo=${encodeURIComponent(repo)}&pr=${encodeURIComponent(pr)}`).catch(() => null),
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
  renderPrHead(prd, repo, pr, score, authorFb);
  renderPrArtifact(prd, sorted, repo, pr);
  renderPrTriage(sorted);
  renderPrFindings(prd, sorted, repo, pr);
  renderPrFiles(prd, repo, pr);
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

/* ---------- Stats ---------- */
async function renderStatsView() {
  view.innerHTML = head(t("page.stats"), t("page.stats.note")) +
    `<div id="st-body">${skel(6)}</div>`;
  pollTimer = pollEvery(loadStatsView, 30000);
  loadStatsView();
}

async function loadStatsView() {
  const host = $("#st-body"); if (!host) return;
  let d = null;
  try { d = await api("/analytics"); } catch (e) { d = null; }
  if (!d) {
    setConn("err");
    host.innerHTML = errBox(t("err.stats")) + empty(t("stats.empty"));
    return;
  }
  setConn("ok");
  host.innerHTML = renderStatsData(d) + statsFindingsPanel() +
    `<div id="st-memory">${skel(3)}</div>`;
  bindStatsFindings();
  bindStatPagers();
  loadMemoryPanel();
}

/* ---------- Stats: repo memory (learnings + feedback tail) ---------- */
async function loadMemoryPanel() {
  const host = $("#st-memory"); if (!host) return;
  let d = null;
  try { d = await api("/memory"); } catch (e) { d = null; }
  if (!host.isConnected) return;   // view changed while fetching
  host.innerHTML = renderMemoryPanel(d);
}

function renderMemoryPanel(d) {
  if (d === null) return "";   // endpoint absent on older backends — hide
  const repos = Array.isArray(d.repos) ? d.repos : [];
  const body = repos.length ? repos.map(r => {
    const items = (r.learnings || []).map(l => {
      const tag = l.kind || l.sentiment || "";
      const meta = [l.author, l.path].filter(Boolean).join(" · ");
      const when = l.ts ? String(l.ts).slice(0, 16).replace("T", " ") : "";
      return `<div class="mem-item">
        <div class="mem-head">
          ${tag ? `<span class="mem-tag">${esc(tag)}</span>` : ""}
          <span class="faint mono" style="font-size:10.5px">${esc([when, meta].filter(Boolean).join(" · "))}</span>
        </div>
        <div class="mem-text">${esc(l.reply_text || l.summary || "")}</div>
      </div>`;
    }).join("");
    return `<details class="mem-repo"><summary>
        <span class="mono" style="font-size:12px">${esc(r.repo)}</span>
        <span class="faint" style="font-size:11px">${esc(t("stats.memory.count", { n: r.count ?? (r.learnings || []).length }))}</span>
      </summary><div class="mem-list">${items}</div></details>`;
  }).join("") : `<div class="faint" style="padding:4px 0">${esc(t("stats.memory.empty"))}</div>`;
  const fb = Array.isArray(d.feedback_tail) ? d.feedback_tail : [];
  const fbBody = fb.length ? `<div style="margin-top:12px;border-top:1px solid var(--line);padding-top:10px">
      <div class="faint" style="font-size:12px;margin-bottom:6px">${esc(t("stats.memory.fb"))}</div>
      ${fb.map(f => `<div class="mem-item">
        <div class="mem-head">
          ${f.verdict ? `<span class="mem-tag">${esc(f.verdict)}</span>` : ""}
          <span class="faint mono" style="font-size:10.5px">${esc([f.repo, f.pr_url].filter(Boolean).join(" · "))}</span>
        </div>
        <div class="mem-text">${esc(f.finding || f.distilled_invariant || f.evidence || "")}</div>
      </div>`).join("")}</div>` : "";
  return panel(t("stats.memory"), t("stats.memory.note", { n: repos.length }),
    body + fbBody);
}

const ST_SEV_KEYS = ["p0", "p1", "p2", "p3"];
const statCell = (v) => v == null ? '<span class="faint">—</span>' : `<span class="mono">${esc(v)}</span>`;
const fmtLastSeen = (v) => {
  if (v == null) return null;
  if (typeof v === "number") return fmtClock(v);
  const s = String(v);
  const p = Date.parse(s);
  return Number.isNaN(p) ? s.slice(0, 16) : new Date(p).toISOString().slice(0, 16).replace("T", " ");
};

function statsSparkline(trend) {
  if (!trend.length) return "";
  const max = Math.max(...trend.map(x => x.count || 0), 1);
  const step = Math.ceil(trend.length / 10) || 1;
  return `<div class="faint" style="font-size:12px;margin-bottom:6px" title="${esc(t("tip.stats_trend"))}">${t("stats.trend")}</div>
    <div class="bars" style="height:48px">${trend.map((x, i) =>
      `<div class="bar-col" title="${esc(x.date)}: ${fmtNum(x.count)}"><div class="bar ${i === trend.length - 1 ? "latest" : ""}" style="height:${Math.max(2, ((x.count || 0) / max) * 100)}%"></div><span class="bar-x">${i % step === 0 ? esc(String(x.date || "").slice(5)) : ""}</span></div>`).join("")}</div>`;
}

const _stPg = { day: 0, repo: 0, model: 0, author: 0 };
const _statTblFns = {};   // table key -> () => inner html, rebuilt per renderStatsData
const _statTblTotals = {};

function regStatTbl(key, headHtml, rowsFor, total) {
  _statTblTotals[key] = total;
  _statTblFns[key] = () => {
    const w = pageWin(total, _stPg[key]); _stPg[key] = w.p;
    return `<table class="tbl"><thead><tr>${headHtml}</tr></thead><tbody>${rowsFor(w)}</tbody></table>` +
      pagerHtml(total, _stPg[key]);
  };
  return `<div id="st-tbl-${key}">${_statTblFns[key]()}</div>`;
}

function bindStatPagers() {
  for (const key of Object.keys(_statTblFns)) {
    bindPager(document.getElementById("st-tbl-" + key), _statTblTotals[key],
      () => _stPg[key], p => { _stPg[key] = p; },
      () => { const el = document.getElementById("st-tbl-" + key); if (el) el.innerHTML = _statTblFns[key](); });
  }
}

function renderStatsData(d) {
  for (const k of Object.keys(_statTblFns)) delete _statTblFns[k];
  for (const k of Object.keys(_statTblTotals)) delete _statTblTotals[k];
  const stat = (label, val, sub) =>
    `<div class="stat"><span class="s-label">${label}</span><span class="s-num" style="font-size:20px">${val}</span><span class="s-sub">${sub || ""}</span></div>`;
  const sev = d.findings_by_severity || {};
  const sevItems = ST_SEV_KEYS.filter(k => Number(sev[k]) > 0);
  const sevSummary = sevItems.length
    ? `<div style="display:flex;gap:14px;flex-wrap:wrap;align-items:center">${sevItems.map(k =>
        `<span style="display:inline-flex;gap:6px;align-items:center">${sevBadge(k)}<b class="mono">${fmtNum(sev[k])}</b></span>`).join("")}</div>`
    : `<span class="faint">${esc(t("an.findings_none"))}</span>`;

  // findings panel: trend sparkline + per-file table, severity summary as fallback
  const trend = Array.isArray(d.findings_trend) ? d.findings_trend : [];
  const byFile = Array.isArray(d.findings_by_file) ? d.findings_by_file : [];
  const findingsBody = statsSparkline(trend) +
    (byFile.length
      ? `<table class="tbl" style="margin-top:${trend.length ? "10px" : "0"}"><thead><tr>
          <th>${t("th.file")}</th><th>${t("stats.count")}</th>
          <th title="${esc(t("tip.stats_by_file"))}">${t("th.sev")}</th>
        </tr></thead><tbody>${byFile.map(f => `<tr>
          <td class="mono" style="font-size:11.5px" title="${esc(f.file)}">${esc(f.file)}</td>
          <td class="num">${fmtNum(f.count)}</td>
          <td>${sevBadge(f.worst_severity)}</td>
        </tr>`).join("")}</tbody></table>`
      : (trend.length ? `<div style="margin-top:10px">${sevSummary}</div>` : sevSummary));

  // reviews per day — area chart primary, paginated table in a collapsible
  const days = Array.isArray(d.reviews_per_day) ? d.reviews_per_day : [];
  const dayLabels = days.map(x => x.date);
  const dayVals = days.map(x => _num(x.count));
  const perDay = panel(t("an.per_day"), "",
    `<div style="padding:6px 0 2px">${lineChart({
      labels: dayLabels, series: [{ values: dayVals }],
      height: 160, fmt: fmtNum, aria: t("an.per_day") })}</div>` +
    (days.length ? `<details class="chart-data"><summary>${esc(t("chart.show_table"))}</summary>` +
      `<div style="padding-top:10px">${regStatTbl("day",
        `<th>${t("th.when")}</th><th>${t("stats.count")}</th>`,
        w => days.slice(w.start, w.end).map(x => `<tr>
          <td class="mono nowrap">${esc(x.date)}</td>
          <td class="num">${fmtNum(x.count)}</td>
        </tr>`).join(""), days.length)}</div></details>` : ""));

  // per repository — new per_repo rows, minimal fallback from top_repos
  const repos = Array.isArray(d.per_repo) && d.per_repo.length ? d.per_repo
    : (Array.isArray(d.top_repos) ? d.top_repos : []).map(r => ({ repo: r.repo, reviews: r.count }));
  const repoHead = `<th title="${esc(t("tip.stats_repo"))}">${t("th.repo")}</th>
        <th>${t("an.reviews")}</th><th>${t("an.success")}</th><th>${t("an.avg_dur")}</th>
        <th>${t("th.findings")}</th><th>${t("th.p0")}</th><th>${t("th.p1")}</th>
        <th>${t("th.p2")}</th><th>${t("th.p3")}</th><th>${t("th.last")}</th>`;
  const repoRow = r => `<tr>
        <td class="mono nowrap" style="font-size:11.5px" title="${esc(r.repo)}">${esc(r.repo)}</td>
        <td class="num">${fmtNum(r.reviews)}</td>
        <td class="num">${fmtPct(r.success_rate)}</td>
        <td class="num dim nowrap">${fmtDur(r.avg_duration_s)}</td>
        <td class="num">${fmtNum(r.findings_total)}</td>
        <td class="num dim">${fmtNum(r.p0)}</td>
        <td class="num dim">${fmtNum(r.p1)}</td>
        <td class="num dim">${fmtNum(r.p2)}</td>
        <td class="num dim">${fmtNum(r.p3)}</td>
        <td class="faint nowrap" style="font-size:11px">${statCell(fmtLastSeen(r.last_seen))}</td>
      </tr>`;
  const perRepo = panel(t("stats.per_repo"), "",
    repos.length ? regStatTbl("repo", repoHead, w => repos.slice(w.start, w.end).map(repoRow).join(""), repos.length)
    : `<span class="faint">—</span>`);

  // per model — new per_model rows, fallback to model_usage counts
  const models = Array.isArray(d.per_model) && d.per_model.length ? d.per_model
    : Object.entries(d.model_usage || {}).map(([model, calls]) => ({ model, calls }));
  const modelRow = m => `<tr>
        <td class="mono" style="font-size:11.5px" title="${esc(m.model)}">${esc(m.model)}</td>
        <td class="num">${fmtNum(m.calls)}</td>
        <td class="num">${fmtNum(m.failures)}</td>
        <td class="num dim nowrap">${fmtDur(m.avg_duration_s)}</td>
        <td class="num">${fmtNum(m.findings_total)}</td>
      </tr>`;
  const perModel = panel(t("stats.per_model"), "",
    models.length ? regStatTbl("model",
      `<th title="${esc(t("tip.stats_model"))}">${t("th.model")}</th>
        <th>${t("stats.calls")}</th><th>${t("stats.failures")}</th>
        <th>${t("an.avg_dur")}</th><th>${t("th.findings")}</th>`,
      w => models.slice(w.start, w.end).map(modelRow).join(""), models.length)
    : `<span class="faint">—</span>`);

  // per author — absent on old backends / runs without author metadata
  const authors = Array.isArray(d.per_author) ? d.per_author : [];
  const authorRow = a => {
    const rate = a && a.reviews ? (Number(a.successes) || 0) / Number(a.reviews) : null;
    return `<tr>
          <td class="mono" style="font-size:11.5px">${esc((a && a.author) || "—")}</td>
          <td class="num">${fmtNum(a && a.reviews)}</td>
          <td class="num">${fmtPct(rate)}</td>
          <td class="num">${fmtNum(a && a.findings_total)}</td>
          <td class="num dim">${fmtNum(a && a.p0)}</td>
          <td class="num dim">${fmtNum(a && a.p1)}</td>
          <td class="num dim">${fmtNum(a && a.p2)}</td>
          <td class="num dim">${fmtNum(a && a.p3)}</td>
          <td class="faint nowrap" style="font-size:11px">${statCell(fmtLastSeen(a && a.last_seen))}</td>
        </tr>`;
  };
  const perAuthor = panel(t("stats.per_author"), "",
    authors.length ? regStatTbl("author",
      `<th title="${esc(t("tip.stats_author"))}">${t("rv.pr.author")}</th>
        <th>${t("an.reviews")}</th><th>${t("an.success")}</th>
        <th>${t("th.findings")}</th>
        <th>${t("th.p0")}</th><th>${t("th.p1")}</th><th>${t("th.p2")}</th><th>${t("th.p3")}</th>
        <th>${t("th.last")}</th>`,
      w => authors.slice(w.start, w.end).map(authorRow).join(""), authors.length)
    : `<div class="faint" style="padding:4px 0">${esc(t("stats.author_none"))}</div>`);

  // resolution — merged/closed PRs joined to their last review (absent on old backends)
  const res = (d && d.resolution) || null;
  const resolution = res ? panel(t("stats.resolution"), t("tip.stats_resolution"),
    `<div class="stats" style="border-bottom:0">
      ${stat(t("stats.merged"), fmtNum(res.merged_prs))}
      ${stat(t("stats.closed"), fmtNum(res.closed_prs))}
      ${stat(t("stats.findings_at_close"), fmtNum(res.avg_findings_on_merged))}
      ${stat(t("stats.score_at_close"), res.score_on_merged == null ? "—" : Number(res.score_on_merged).toFixed(1))}
    </div>`)
    : "";

  // outdated rate — absent on old backends / runs without tracked findings
  const od = (d && d.outdated) || null;
  const odSub = od && od.total ? `${fmtNum(od.resolved)}/${fmtNum(od.total)}` : "";
  const odRate = od && od.rate != null ? fmtPct(od.rate) : "—";

  const cmds = Array.isArray(d.per_command) ? d.per_command : [];
  const outs = Array.isArray(d.per_outcome) ? d.per_outcome : [];
  const errs = Array.isArray(d.top_errors) ? d.top_errors : [];
  const smallTbl = (title, rows, cols) => rows.length
    ? panel(title, "", `<table class="tbl"><thead><tr>${cols.map(c =>
        `<th${c.tip ? ` title="${esc(t(c.tip))}"` : ""}>${t(c.label)}</th>`).join("")}</tr></thead><tbody>${rows.map(r =>
        `<tr>${cols.map(c => `<td class="${c.num ? "num" : ""}">${c.html(r)}</td>`).join("")}</tr>`).join("")}</tbody></table>`)
    : "";
  const tail =
    smallTbl(t("stats.commands"), cmds, [
      { label: "th.command", html: r => statCell(r.command) },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]) +
    smallTbl(t("stats.outcomes"), outs, [
      { label: "rv.outcome", html: r => esc(r.outcome || "—") },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]) +
    smallTbl(t("stats.top_errors"), errs, [
      { label: "th.error", html: r => `<span class="dim" style="display:inline-block;max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom" title="${esc(r.error)}">${esc(r.error)}</span>` },
      { label: "stats.count", num: true, html: r => fmtNum(r.count) }]);

  // KPI cards — deltas compare last 7 days vs the 7 before (14-day window)
  const tk = hasTokenData(d) ? d.tokens : null;
  const tkTotals = tk ? (tk.totals || {}) : {};
  const tkTotal = tk
    ? (_num(tkTotals.total_tokens) || (_num(tkTotals.prompt_tokens) || 0) + (_num(tkTotals.completion_tokens) || 0))
    : 0;
  const tkDayVals = tk
    ? (Array.isArray(tk.per_day) ? tk.per_day : []).map(_tokDayVal)
    : [];
  const fVals = trend.map(x => _num(x.count));
  const kpis = `<div class="panel kpi-panel"><div class="kpi-grid">
      ${kpiCard({ label: t("an.reviews"), value: fmtNum(d.reviews_total),
        delta: winDelta(dayVals), spark: sparkline(dayVals) })}
      ${kpiCard({ label: t("an.success"), value: fmtPct(d.success_rate),
        sub: `${fmtNum(d.failures)} ${t("stats.failed")}` })}
      ${kpiCard({ label: t("an.avg_dur"), value: fmtDur(d.avg_duration_s) })}
      ${kpiCard({ label: t("stats.findings"), value: fmtNum(d.findings_total),
        delta: winDelta(fVals), spark: sparkline(fVals) })}
      ${tk ? kpiCard({ label: t("tk.total"), value: fmtCompact(tkTotal),
        delta: winDelta(tkDayVals), spark: sparkline(tkDayVals) }) : ""}
      ${tk && tk.cache_hit_rate != null ? kpiCard({ label: t("tk.cache_hit"),
        value: fmtPct(tk.cache_hit_rate),
        sub: `${fmtCompact(_num(tkTotals.cache_read_tokens))} / ${fmtCompact(_num(tkTotals.prompt_tokens))}` }) : ""}
      ${kpiCard({ label: t("stats.outdated"), value: odRate, sub: odSub })}
    </div></div>`;

  return kpis +
    panel(t("an.findings"), "", findingsBody) +
    perDay + (tk ? tokenUsagePanel(tk) : "") +
    `${perRepo}${perModel}${perAuthor}${resolution}${tail}`;
}

/* ---------- Stats: all-findings table + CSV export ---------- */
const PAGE_SIZE = 20;
const _stf = { q: "", sev: "all", rows: null, runs: null, page: 0 };  // rows/runs: null = loading/failed

function pageWin(total, page) {
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const p = Math.min(Math.max(0, page | 0), pages - 1);
  return { p, pages, start: p * PAGE_SIZE, end: Math.min(total, (p + 1) * PAGE_SIZE) };
}

function pagerHtml(total, page) {
  const w = pageWin(total, page);
  if (w.pages <= 1) return "";
  return `<div class="pager" role="navigation" aria-label="${esc(t("pg.aria"))}">
    <button class="btn btn-ghost btn-sm" data-pg="-1"${w.p === 0 ? " disabled" : ""}>${esc(t("pg.prev"))}</button>
    <span class="t-meta">${esc(t("pg.info", { from: w.start + 1, to: w.end, total }))}</span>
    <button class="btn btn-ghost btn-sm" data-pg="1"${w.p >= w.pages - 1 ? " disabled" : ""}>${esc(t("pg.next"))}</button>
  </div>`;
}

function bindPager(host, total, getPage, setPage, rerender) {
  if (!host) return;
  host.querySelectorAll("[data-pg]").forEach(b => b.onclick = () => {
    setPage(getPage() + (+b.dataset.pg));
    rerender();
  });
}

function statsFindingsPanel() {
  const sevBtn = (s) =>
    `<button class="btn btn-sm stf-sev${s === _stf.sev ? " on" : ""}" data-sev="${s}">${s === "all" ? esc(t("stats.sev_all")) : "P" + s[1].toUpperCase()}</button>`;
  return panel(t("stats.all_findings"), t("stats.all_findings.note"),
    `<div class="toolbar" style="margin-bottom:10px">
      <input id="stf-q" type="search" placeholder="${esc(t("stats.fnd_filter_ph"))}" value="${esc(_stf.q)}" aria-label="${esc(t("stats.fnd_filter_aria"))}">
      <span id="stf-sev" style="display:flex;gap:6px">${["all", "p0", "p1", "p2", "p3"].map(sevBtn).join("")}</span>
      <button class="btn btn-ghost btn-sm" id="stf-csv"${_stf.rows && statsFindingsFiltered().length ? "" : " disabled"}>${t("stats.export_csv")}</button>
      <span class="t-meta" id="stf-meta"></span>
    </div>
    <div id="stf-verdicts" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px"></div>
    <div id="stf-body">${skel(5)}</div>`);
}

function flattenRunFindings(runs) {
  const rows = [];
  for (const r of runs || []) {
    if (!r || !Array.isArray(r.findings)) continue;
    const repo = String(r.repo || "");
    const pr = prNum(r.pr ?? r.pull_request ?? r.pr_number ?? r.api_url);
    const ts = runTs(r);
    const model = String(r.model || "");
    const outcome = runStatus(r) || String(r.outcome || "");
    for (const f of r.findings) {
      if (!f || typeof f !== "object") continue;
      rows.push({
        ts, repo, pr,
        severity: String(f.severity || "").toUpperCase(),
        file: String(f.file || ""),
        line: f.line ?? "",
        title: String(f.title || ""),
        model, outcome,
      });
    }
  }
  rows.sort((a, b) => b.ts - a.ts);
  return rows;
}

function statsFindingsFiltered() {
  const q = (_stf.q || "").toLowerCase();
  const sev = (_stf.sev || "all").toUpperCase();
  return (_stf.rows || []).filter(r => {
    if (sev !== "ALL" && r.severity !== sev) return false;
    if (q && !(r.title + " " + r.file + " " + r.repo).toLowerCase().includes(q)) return false;
    return true;
  });
}

function statsFindingRow(r) {
  const loc = r.file + (r.line !== "" && r.line != null ? ":" + r.line : "");
  const href = r.repo && r.pr ? rvHref(r.repo, r.pr) : "";
  return `<tr>
    <td class="nowrap faint mono" style="font-size:11px">${r.ts ? esc(fmtClock(r.ts)) : "—"}</td>
    <td class="mono nowrap" style="font-size:11.5px">${href
      ? `<a href="${href}" title="${esc(r.repo)}">${esc(r.repo)} <span class="faint">#${esc(r.pr)}</span></a>`
      : esc(r.repo || "—")}</td>
    <td>${sevBadge(r.severity)}</td>
    <td class="mono" style="font-size:11.5px;max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(loc)}">${esc(loc || "—")}</td>
    <td class="dim" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(r.title)}">${esc(r.title || "—")}</td>
    <td class="mono dim" style="font-size:11px">${esc(r.model || "—")}</td>
  </tr>`;
}

function renderStatsFindings() {
  const body = $("#stf-body"), meta = $("#stf-meta"), csv = $("#stf-csv");
  const vhost = $("#stf-verdicts");
  if (vhost) {
    const counts = {};
    if (_stf.runs) for (const it of latestVerdicts(_stf.runs, 100000)) {
      counts[it.v.key] = (counts[it.v.key] || 0) + 1;
    }
    const keys = ["approve", "approve_comments", "changes_suggested", "request_changes"];
    vhost.innerHTML = keys.filter(k => counts[k]).map(k =>
      `<span class="vchip${k === "request_changes" ? " req" : ""}">${esc(t("art.verdict." + k))} · ${counts[k]}</span>`).join("") +
      (keys.some(k => counts[k]) ? `<span class="faint" style="font-size:11px;align-self:center">${esc(t("stats.verdict_dist.note"))}</span>` : "");
  }
  if (!body) return;
  if (_stf.rows === null) {
    body.innerHTML = errBox(t("err.findings"));
    if (meta) meta.textContent = "";
    if (csv) csv.disabled = true;
    return;
  }
  const rows = statsFindingsFiltered();
  const w = pageWin(rows.length, _stf.page);
  _stf.page = w.p;
  if (csv) csv.disabled = !rows.length;
  if (meta) meta.textContent = t("rv.findings.count", { n: rows.length });
  if (!rows.length) {
    body.innerHTML = empty(_stf.rows.length ? t("empty.fnd_filter") : t("empty.all_findings"));
    return;
  }
  body.innerHTML = `<table class="tbl"><thead><tr>
      <th>${t("th.when")}</th><th>${t("th.repo")}</th><th>${t("th.sev")}</th>
      <th>${t("th.file")}</th><th>${t("th.title")}</th><th>${t("th.model")}</th>
    </tr></thead><tbody>${rows.slice(w.start, w.end).map(statsFindingRow).join("")}</tbody></table>` +
    pagerHtml(rows.length, _stf.page);
  bindPager(body, rows.length, () => _stf.page, p => { _stf.page = p; }, renderStatsFindings);
}

function bindStatsFindings() {
  const q = $("#stf-q");
  if (q) q.oninput = () => { _stf.q = q.value; _stf.page = 0; renderStatsFindings(); };
  document.querySelectorAll("#stf-sev [data-sev]").forEach(b => b.onclick = () => {
    _stf.sev = b.dataset.sev; _stf.page = 0;
    document.querySelectorAll("#stf-sev [data-sev]").forEach(x => {
      x.classList.toggle("on", x === b);
    });
    renderStatsFindings();
  });
  const csv = $("#stf-csv");
  if (csv) csv.onclick = exportStatsFindingsCsv;
  loadStatsFindings();
}

async function loadStatsFindings() {
  const body = $("#stf-body"); if (!body) return;
  const runs = await fetchRuns("?limit=2000");
  _stf.runs = Array.isArray(runs) ? runs : null;
  _stf.rows = _stf.runs ? flattenRunFindings(_stf.runs) : null;
  renderStatsFindings();
}

const csvCell = (v) => {
  const s = String(v ?? "");
  return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
};

function exportStatsFindingsCsv() {
  const rows = statsFindingsFiltered();
  if (!rows.length) return;
  const head = ["When", "Repo", "PR", "Severity", "File", "Line", "Title", "Model", "Outcome"];
  const lines = [head.map(csvCell).join(",")];
  for (const r of rows) {
    lines.push([
      r.ts ? new Date(r.ts * 1000).toISOString() : "",
      r.repo, r.pr, r.severity, r.file, r.line, r.title, r.model, r.outcome,
    ].map(csvCell).join(","));
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" }));
  a.download = "findings.csv";
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

const _evPg = { runs: 0, cases: 0 };
let _evalData = null;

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

/* ---------- Wiki ---------- */
let _wikiRepos = [], _wikiQ = "", _wikiDoc = null, _wikiPage = 0, _wikiBusy = false;

const fmtAgo = (iso) => {
  const ms = Date.now() - Date.parse(iso || "");
  if (!isFinite(ms) || ms < 0) return "";
  const s = ms / 1000;
  if (s < 60) return Math.floor(s) + "s";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  return Math.floor(s / 86400) + "d";
};

async function renderWiki() {
  _wikiRepos = []; _wikiQ = ""; _wikiDoc = null;
  view.innerHTML = head(t("page.wiki"), t("page.wiki.note")) +
    `<div id="wk-body">${skel(4)}</div>`;
  try {
    const d = await api("/wiki");
    setConn("ok");
    _wikiRepos = d.repos || [];
    renderWikiList();
  } catch (e) {
    setConn("err");
    $("#wk-body").innerHTML = errBox(t("err.generic"));
  }
}

function renderWikiList() {
  const q = _wikiQ.toLowerCase();
  const repos = _wikiRepos.filter(r => !q || r.name.toLowerCase().includes(q));
  $("#wk-body").innerHTML =
    `<div class="toolbar" style="margin-bottom:12px">
      <input id="wk-q" type="search" placeholder="${esc(t("wk.search_ph"))}" value="${esc(_wikiQ)}" aria-label="${esc(t("wk.search_ph"))}" style="max-width:340px">
      <span class="t-meta">${t("wk.repos", { n: _wikiRepos.length })}</span>
    </div>` +
    (repos.length ? `<div class="wk-grid">${repos.map(r => {
      const ago = r.has_wiki ? fmtAgo(r.wiki_updated_at) : "";
      return `
      <div class="panel wk-card" data-open="${esc(r.name)}" role="button" tabindex="0" aria-label="${esc(r.name)}">
        <div class="wk-card-head">
          <span class="wk-card-name" title="${esc(r.path || r.name)}">${esc(r.name)}</span>
          ${r.local ? `<span class="st st-run">${esc(t("wk.local"))}</span>` : ""}
        </div>
        <div class="wk-card-meta faint">
          ${r.reviews ? t("wk.reviews", { n: fmtNum(r.reviews) }) : esc(r.path || "")}
          ${r.last_seen ? " · " + esc(String(r.last_seen).slice(0, 10)) : ""}
        </div>
        <div class="wk-card-status faint">
          ${r.has_wiki
            ? `<span class="st st-idle">${esc(t("wk.pages_n", { n: r.wiki_pages || 0 }))}</span>
               <span>${ago ? t("wk.updated", { ago }) : ""}${r.wiki_generator === "llm" ? " · " + esc(t("wk.gen_ai")) : ""}</span>`
            : `<span>${esc(t("wk.no_wiki"))}</span>`}
        </div>
        <div class="wk-card-actions">
          <button class="btn btn-ghost btn-sm wk-gen" data-repo="${esc(r.name)}" data-mode="${r.has_wiki ? "sync" : "gen"}">${r.has_wiki ? t("wk.sync") : t("wk.generate")}</button>
          <button class="btn btn-sm wk-open" data-repo="${esc(r.name)}">${t("wk.open")}</button>
        </div>
      </div>`;
    }).join("")}</div>`
    : empty(t("wk.no_repos"))) +
    `<div id="wk-detail"></div>`;
  $("#wk-q").oninput = e => { _wikiQ = e.target.value; renderWikiList(); $("#wk-q").focus(); };
  document.querySelectorAll(".wk-open").forEach(b => b.onclick = ev => { ev.stopPropagation(); wikiOpen(b.dataset.repo); });
  document.querySelectorAll(".wk-gen").forEach(b => b.onclick = ev => { ev.stopPropagation(); wikiGenerate(b.dataset.repo, b); });
  document.querySelectorAll(".wk-card[data-open]").forEach(c => {
    c.onclick = () => wikiOpen(c.dataset.open);
    c.onkeydown = e => { if (e.key === "Enter") wikiOpen(c.dataset.open); };
  });
}

async function wikiOpen(repo) {
  const det = $("#wk-detail"); if (!det) return;
  det.innerHTML = skel(3);
  det.scrollIntoView({ behavior: "smooth", block: "start" });
  try {
    const d = await api("/wiki?repo=" + encodeURIComponent(repo));
    if (d.available === false) {
      det.innerHTML = panel(t("wk.repo"), esc(repo),
        `<div class="e-hint">${esc(t("wk.unavailable"))}</div>`);
      return;
    }
    if (d.generated && d.pages && d.pages.length) {
      _wikiDoc = d; _wikiPage = 0;
      renderWikiDoc();
    } else {
      renderWikiCta(d);
    }
  } catch (e) {
    det.innerHTML = errBox(t("err.generic"));
  }
}

function renderWikiCta(d) {
  const det = $("#wk-detail"); if (!det) return;
  const st = d.stats || {};
  det.innerHTML =
    `<div class="panel wk-cta">
      <div class="wk-cta-title">${esc(d.repo || d.root_name || "")}</div>
      <div class="wk-cta-sub">${esc(t("wk.cta_sub", {
        files: fmtNum(st.file_count || 0), dirs: fmtNum(st.dir_count || 0) }))}</div>
      <button class="btn" id="wk-cta-gen">${t("wk.generate")}</button>
    </div>`;
  $("#wk-cta-gen").onclick = ev => {
    const local = _wikiRepos.find(r => r.name === (d.repo || "") && r.local) ||
                 (d.repo === "local");
    const repoName = local ? "local" : (d.repo || "");
    wikiGenerate(repoName, ev.target);
  };
}

async function wikiGenerate(repo, btn) {
  if (_wikiBusy) return;
  _wikiBusy = true;
  const isLocal = repo === "local" || _wikiRepos.find(r => r.name === repo && r.local);
  if (!isLocal) { _wikiBusy = false; wikiOpen(repo); return; }
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = t("wk.generating"); }
  try {
    const d = await fetch(API + "/wiki/generate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo: "local" }),
    }).then(r => r.json());
    if (d.ok && d.pages) {
      toast(t("wk.generated"), "ok");
      _wikiDoc = d; _wikiPage = 0;
      const r = _wikiRepos.find(x => x.local);
      if (r) { r.has_wiki = true; r.wiki_updated_at = d.updated_at; r.wiki_pages = d.pages.length; r.wiki_generator = d.generator; }
      renderWikiDoc();
    } else {
      toast(d.error || t("set.save_fail"), "err");
    }
  } catch (e) {
    toast(t("set.save_fail"), "err");
  }
  _wikiBusy = false;
  if (btn) { btn.disabled = false; btn.textContent = old; }
}

function mdInline(s) {
  return esc(s)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/\[([^\]\n]+)\]\((https?:[^)\s]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
}

function mdHtml(src) {
  const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
  let html = "", inCode = false, codeBuf = [], listTag = null, tbl = null;
  const closeList = () => { if (listTag) { html += `</${listTag}>`; listTag = null; } };
  const closeTable = () => {
    if (!tbl) return;
    html += "<table class=\"tbl\"><thead><tr>" +
      tbl.head.map(c => `<th>${mdInline(c.trim())}</th>`).join("") +
      "</tr></thead><tbody>" +
      tbl.rows.map(r => "<tr>" + r.map(c => `<td>${mdInline(c.trim())}</td>`).join("") + "</tr>").join("") +
      "</tbody></table>";
    tbl = null;
  };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    if (/^```/.test(line)) {
      if (inCode) { html += `<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`; codeBuf = []; inCode = false; }
      else { closeList(); closeTable(); inCode = true; }
      continue;
    }
    if (inCode) { codeBuf.push(raw); continue; }
    if (/^\|.*\|\s*$/.test(line)) {
      closeList();
      const cells = line.slice(1, -1).split("|").map(c => c.trim());
      if (cells.every(c => /^:?-{2,}:?$/.test(c))) continue; // separator row
      if (!tbl) tbl = { head: cells, rows: [] };
      else tbl.rows.push(cells);
      continue;
    }
    closeTable();
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { closeList(); html += `<h${h[1].length}>${mdInline(h[2])}</h${h[1].length}>`; continue; }
    const li = line.match(/^\s*[-*]\s+(.*)$/);
    if (li) {
      closeTable();
      if (listTag !== "ul") { closeList(); html += "<ul>"; listTag = "ul"; }
      html += `<li>${mdInline(li[1])}</li>`; continue;
    }
    const oli = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (oli) {
      closeTable();
      if (listTag !== "ol") { closeList(); html += "<ol>"; listTag = "ol"; }
      html += `<li>${mdInline(oli[1])}</li>`; continue;
    }
    closeList();
    if (!line.trim()) { html += ""; continue; }
    if (/^>\s?/.test(line)) { html += `<blockquote>${mdInline(line.replace(/^>\s?/, ""))}</blockquote>`; continue; }
    if (/^---+\s*$/.test(line)) { html += "<hr>"; continue; }
    html += `<p>${mdInline(line)}</p>`;
  }
  if (inCode) html += `<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`;
  closeList(); closeTable();
  return html;
}

function renderWikiDoc() {
  const det = $("#wk-detail"); if (!det || !_wikiDoc) return;
  const d = _wikiDoc;
  const pages = d.pages || [];
  _wikiPage = Math.min(_wikiPage, Math.max(0, pages.length - 1));
  const ago = fmtAgo(d.updated_at || d.generated_at);
  const badges = [
    d.gitnexus_indexed ? `<span class="st st-run">${esc(t("wk.gnx"))}</span>` : "",
    d.codegraph_indexed ? `<span class="st st-idle">${esc(t("wk.cgx"))}</span>` : "",
    `<span class="st st-idle">${esc(d.generator === "llm" ? t("wk.gen_ai") : t("wk.structural"))}</span>`,
  ].filter(Boolean).join(" ");
  const pg = pages[_wikiPage] || { title: "", content: "" };
  det.innerHTML =
    `<button class="btn btn-ghost btn-sm wk-back" id="wk-back">← ${esc(t("wk.back"))}</button>
     <div class="wk-doc-head">
       <div>
         <div class="wk-doc-title">${esc(d.repo || d.root_name || "")}</div>
         <div class="wk-doc-sub">${ago ? esc(t("wk.updated", { ago })) : ""} ${badges}</div>
       </div>
       <button class="btn btn-sm" id="wk-sync">${t("wk.sync")}</button>
     </div>
     <div class="wk-layout">
       <nav class="wk-toc" aria-label="${esc(t("wk.pages"))}">
         <div class="wk-toc-title">${esc(t("wk.pages"))}</div>
         ${pages.map((p, i) => `<a href="#" data-pg="${i}" class="${i === _wikiPage ? "on" : ""}">${esc(p.title)}</a>`).join("")}
       </nav>
       <article class="wk-page" id="wk-page">${mdHtml(pg.content)}</article>
     </div>`;
  $("#wk-back").onclick = () => { _wikiDoc = null; renderWikiList(); window.scrollTo(0, 0); };
  $("#wk-sync").onclick = ev => wikiGenerate("local", ev.target);
  det.querySelectorAll(".wk-toc a").forEach(a => a.onclick = ev => {
    ev.preventDefault();
    _wikiPage = Number(a.dataset.pg);
    renderWikiDoc();
  });
}

/* ---------- Codebase scan ---------- */
const _scanState = { sev: "all", rule: "", sel: null };
let _scanData = null, _scanPg = { n: 1 };

const SC_SEV_ORDER = { high: 0, medium: 1, low: 2 };

function scSevBadge(sev) {
  const cls = sev === "high" ? "bad" : sev === "medium" ? "mid" : "";
  return `<span class="st ${cls === "" ? "st-idle" : cls === "bad" ? "st-err" : "st-run"}">${esc(t("sc." + sev))}</span>`;
}

async function renderScan() {
  view.innerHTML = head(t("page.scan"), t("page.scan.note")) +
    `<div id="sc-body">${skel(5)}</div>`;
  try {
    const d = await api("/scan");
    setConn("ok");
    _scanData = d; _scanState.sel = null; _scanState.sev = "all"; _scanState.rule = ""; _scanPg.n = 1;
    renderScanData();
  } catch (e) {
    setConn("err");
    $("#sc-body").innerHTML = errBox(t("err.generic"));
  }
}

function scanFiltered() {
  const d = _scanData || {};
  const sev = _scanState.sev, rule = _scanState.rule.toLowerCase();
  return (d.findings || []).filter(f =>
    (sev === "all" || f.severity === sev) &&
    (!rule || f.rule.toLowerCase().includes(rule) || f.file.toLowerCase().includes(rule)));
}

function renderScanData() {
  const d = _scanData || {};
  const bs = d.by_severity || {};
  const stat = (label, val, cls) =>
    `<div class="stat"><span class="s-label">${esc(label)}</span><span class="s-num ${cls || ""}">${esc(val)}</span></div>`;
  const chip = (id, label, n) =>
    `<button type="button" class="btn btn-sm sc-sev${_scanState.sev === id ? " on" : ""}" data-sev="${id}">${esc(label)} <b class="mono">${fmtNum(n ?? 0)}</b></button>`;
  const rules = Object.keys(d.by_rule || {}).sort();
  const rows = scanFiltered().sort((a, b) =>
    (SC_SEV_ORDER[a.severity] ?? 9) - (SC_SEV_ORDER[b.severity] ?? 9) || a.file.localeCompare(b.file) || a.line - b.line);
  const w = pageWin(rows.length, _scanPg.n); _scanPg.n = w.p;
  const sel = _scanState.sel;

  $("#sc-body").innerHTML =
    panel("", esc((d.root || "") + (d.generated_at ? " · " + t("sc.generated", { ms: d.duration_ms ?? "—" }) : "")),
      `<div class="stats" style="margin-bottom:12px">
        ${stat(t("sc.files"), fmtNum(d.files_scanned))}
        ${stat(t("sc.findings"), fmtNum(d.findings_total))}
        ${stat(t("sc.high"), fmtNum(bs.high || 0), (bs.high || 0) ? "bad" : "")}
        ${stat(t("sc.medium"), fmtNum(bs.medium || 0))}
        ${stat(t("sc.low"), fmtNum(bs.low || 0))}
      </div>
      <div class="toolbar" style="margin-bottom:10px">
        <div class="chip-row" id="sc-sev">
          ${chip("all", t("sc.all"), d.findings_total)}
          ${chip("high", t("sc.high"), bs.high)}
          ${chip("medium", t("sc.medium"), bs.medium)}
          ${chip("low", t("sc.low"), bs.low)}
        </div>
        <select id="sc-rule" class="set-input set-select" style="max-width:260px" aria-label="${esc(t("sc.rule"))}">
          <option value="">${esc(t("sc.filter_rule"))}</option>
          ${rules.map(r => `<option value="${esc(r)}"${r === _scanState.rule ? " selected" : ""}>${esc(r)} (${fmtNum(d.by_rule[r])})</option>`).join("")}
        </select>
        <button class="btn btn-ghost btn-sm" id="sc-rescan">${t("sc.rescan")}</button>
      </div>`) +
    panel(t("sc.findings"), t("sc.occurrences", { n: rows.length }),
      rows.length ? `<table class="tbl"><thead><tr>
        <th></th><th>${t("sc.rule")}</th><th>${t("sc.location")}</th><th>${t("sc.snippet")}</th>
      </tr></thead><tbody>${rows.slice(w.start, w.end).map((f, i) => {
        const idx = w.start + i;
        const on = sel && sel.file === f.file && sel.line === f.line && sel.rule === f.rule;
        return `<tr class="sc-row${on ? " on" : ""}" data-i="${idx}" style="cursor:pointer">
          <td style="width:14px">${scSevBadge(f.severity)}</td>
          <td class="mono" style="font-size:11.5px;white-space:nowrap">${esc(f.rule)}</td>
          <td class="mono faint" style="font-size:11.5px;white-space:nowrap">${esc(f.file)}:${f.line}</td>
          <td class="mono faint" style="font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:420px">${esc(f.snippet)}</td>
        </tr>`;
      }).join("")}</tbody></table>` + pagerHtml(rows.length, _scanPg.n)
      : `<div class="e-hint">${esc(t("sc.empty"))}</div>`) +
    (sel ? scanDetailHtml(sel, rows) : "");

  $("#sc-sev").onclick = (e) => {
    const c = e.target.closest(".sc-sev"); if (!c) return;
    _scanState.sev = c.dataset.sev; _scanState.sel = null; _scanPg.n = 1;
    renderScanData();
  };
  const rs = $("#sc-rule");
  if (rs) rs.onchange = () => { _scanState.rule = rs.value; _scanState.sel = null; _scanPg.n = 1; renderScanData(); };
  const rb = $("#sc-rescan");
  if (rb) rb.onclick = async () => {
    rb.disabled = true; rb.textContent = t("sc.scanning");
    try {
      const nd = await fetch(API + "/scan?fresh=1", { cache: "no-store" }).then(r => r.json());
      _scanData = nd; _scanState.sel = null; _scanPg.n = 1;
      renderScanData();
    } catch (e) { toast(t("set.save_fail"), "err"); }
    rb.disabled = false; rb.textContent = t("sc.rescan");
  };
  document.querySelectorAll("#sc-body .sc-row").forEach(tr => {
    tr.onclick = () => {
      const f = rows[+tr.dataset.i];
      _scanState.sel = f; renderScanData();
    };
  });
  const pagerHost = $("#sc-body .tbl")?.closest(".panel");
  if (pagerHost) bindPager(pagerHost, rows.length, () => _scanPg.n, p => { _scanPg.n = p; }, renderScanData);
}

function scanDetailHtml(sel, rows) {
  const sameFile = (rows.length ? _scanData.findings : [])
    .filter(f => f.rule === sel.rule && f.file === sel.file)
    .sort((a, b) => a.line - b.line);
  return panel(t("sc.detail"), `${esc(sel.rule)} · ${esc(sel.file)}:${sel.line}`,
    `<div class="sc-detail">
      <div class="sc-detail-meta">${scSevBadge(sel.severity)}
        <span class="mono faint" style="font-size:11px">${esc(sel.file)}:${sel.line}</span></div>
      <pre class="sc-snippet">${esc(sel.snippet)}</pre>
      ${sameFile.length > 1 ? `<div class="faint" style="font-size:11.5px;margin:8px 0 4px">${esc(t("sc.same_file"))} · ${sameFile.length}</div>
        <div class="mono" style="font-size:11.5px;line-height:1.7">${sameFile.map(f =>
          `<div class="${f.line === sel.line ? "sc-hl" : ""}">:${f.line}  ${esc(f.snippet.slice(0, 120))}</div>`).join("")}</div>` : ""}
    </div>`);
}

/* ---------- Settings ---------- */
// VI display names for schema field labels; falls back to the server `label`.
const SET_LABEL_VI = {
  "model": "Model chính",
  "fallback_models": "Model dự phòng",
  "model_weak": "Model yếu",
  "ai_timeout": "Timeout LLM (giây)",
  "http_request_timeout": "Timeout HTTP request (giây)",
  "num_retries": "Số lần retry mỗi LLM call",
  "retry_same_model_on_timeout": "Retry cùng model khi timeout",
  "retry_same_model_on_length": "Retry cùng model khi lỗi độ dài",
  "response_language": "Ngôn ngữ phản hồi",
  "log_level": "Mức log",
  "max_output_tokens": "Token output tối đa",
  "custom_model_max_tokens": "Token tối đa cho custom model",
  "publish_output": "Nơi publish output review",
  "publish_output_progress": "Publish tiến trình output",
  "deployment_type": "Kiểu triển khai GitHub",
  "app_id": "GitHub App ID",
  "installation_id": "GitHub App installation ID",
  "api_base": "API base URL",
  "enable_large_pr_chunking": "Chia chunk PR lớn",
  "max_number_of_calls": "Số LLM call tối đa mỗi review",
  "semantic_chunking": "Chunking theo ngữ nghĩa",
  "chunk_prior_findings_summary": "Tóm tắt findings trước theo chunk",
  "business_logic_pass_enabled": "Bật pass business-logic",
  "business_logic_pass_model": "Model cho pass business-logic",
  "business_logic_pass_timeout_seconds": "Timeout pass business-logic (giây)",
  "business_logic_pass_repo_context_max_chars": "Repo context tối đa (ký tự)",
  "business_logic_pass_max_chunks": "Số chunk tối đa của pass",
  "finding_verification_enabled": "Xác minh findings",
  "finding_verification_batch_size": "Kích thước batch xác minh",
  "finding_verification_timeout_seconds": "Timeout xác minh (giây)",
  "finding_verification_total_timeout_seconds": "Tổng timeout xác minh (giây)",
  "learnings_enabled": "Bật learnings theo repo",
  "learnings_max_chars": "Learnings tối đa (ký tự)",
  "inline_key_issues": "Inline các issue quan trọng",
  "persistent_inline_comments": "Comment inline tồn tại",
  "num_max_findings": "Số findings tối đa mỗi review",
  "enable_review_skip": "Bỏ qua review khi không có thay đổi",
  "final_update_message": "Tin nhắn cập nhật cuối",
  "enable_intro_text": "Bật text giới thiệu",
  "enable_help_text": "Bật text hướng dẫn",
  "enable_review_coverage_footer": "Bật footer coverage review",
  "require_risk_assessment": "Bắt buộc đánh giá rủi ro",
  "require_merge_recommendation": "Bắt buộc khuyến nghị merge",
  "require_failure_modes": "Bắt buộc liệt kê failure modes",
  "review_dimensions_enabled": "Bật review theo nhiều chiều",
  "enabled": "Bật skills",
  "paths": "Đường dẫn skills",
  "max_skills_tokens": "Token skills tối đa",
};

const humanizeSettingKey = (k) => k
  .replace(/^(?:shino_|ai_review_)/, "")
  .split("_").filter(Boolean)
  .map(w => w[0].toUpperCase() + w.slice(1)).join(" ");

const settingLabel = (key, meta) => {
  if (lang === "vi" && SET_LABEL_VI[key]) return SET_LABEL_VI[key];
  return (meta && meta.label) || humanizeSettingKey(key) || key;
};

const _setGroupNames = () => ({
  model: t("set.groups.model"), github: t("set.groups.github"),
  openai: t("set.groups.openai"), review: t("set.groups.review"),
  skills: t("set.groups.skills"),
});

let _setNavItems = [];

function setActiveTab(targetId) {
  document.querySelectorAll("#set-body .set-card, #set-body #llm-panel").forEach(el => {
    el.hidden = el.id !== targetId;
  });
  document.querySelectorAll("#set-nav .set-nav-link").forEach(b => {
    b.classList.toggle("active", b.dataset.target === targetId);
    b.setAttribute("aria-selected", b.dataset.target === targetId ? "true" : "false");
  });
}

async function renderSettings() {
  _setNavItems = [];
  view.innerHTML = head(t("page.settings"), t("page.settings.note") + " · " + t("set.note_restart")) +
    `<nav class="set-nav" id="set-nav" role="tablist" hidden></nav>` +
    `<div id="set-body">${skel(6)}</div>`;
  const body = $("#set-body");
  body.addEventListener("click", onSettingClick);
  body.addEventListener("input", onSetFieldInput);
  body.addEventListener("change", onSetFieldInput);
  const nav = $("#set-nav");
  nav.onclick = (e) => {
    const b = e.target.closest(".set-nav-link");
    if (!b) return;
    setActiveTab(b.dataset.target);
    nav.parentElement.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  await loadSettings();
}

async function loadSettings() {
  const body = $("#set-body"); if (!body) return;
  try {
    const [d, schema, llm] = await Promise.all([
      api("/settings"),
      api("/settings/schema").catch(() => null),
      api("/llm").catch(() => null),
    ]);
    setConn("ok");
    // key -> schema field ({type, hint, writable}); absent = read-only
    const meta = {};
    for (const g of (schema && schema.groups) || [])
      for (const f of g.fields || []) meta[f.key] = f;
    const names = _setGroupNames();
    const groups = d.groups || [];
    body.innerHTML = (llm ? llmPanelHtml(llm) : "") +
      (groups.length ? groups.map(g => settingsCardHtml(g, meta, names)).join("")
        : empty(t("empty.settings")));
    // section tabs — one card visible at a time (Cubic-style settings tabs)
    const prevTab = (document.querySelector("#set-nav .set-nav-link.active") || {}).dataset?.target;
    const nav = $("#set-nav");
    if (nav) {
      _setNavItems = [];
      if (llm) _setNavItems.push({ id: "llm-panel", label: t("llm.title") });
      for (const g of groups) _setNavItems.push({ id: "set-" + g.section, label: names[g.section] || g.section });
      nav.hidden = _setNavItems.length < 2;
      nav.innerHTML = _setNavItems.map((c, i) =>
        `<button type="button" role="tab" class="set-nav-link" data-target="${esc(c.id)}"
          aria-selected="${i === 0 ? "true" : "false"}">${esc(c.label)}</button>`).join("");
      const keep = _setNavItems.find(c => c.id === prevTab) ? prevTab : _setNavItems[0].id;
      if (_setNavItems.length >= 2) setActiveTab(keep);
      else document.querySelectorAll("#set-body .set-card, #set-body #llm-panel").forEach(el => { el.hidden = false; });
    } else {
      document.querySelectorAll("#set-body .set-card, #set-body #llm-panel").forEach(el => { el.hidden = false; });
    }
  } catch (e) {
    setConn("err");
    body.innerHTML = errBox(t("err.settings"));
  }
}

/* Client-side control mapping: schema `type` + a small enum table for
   known-small domains. Anything else falls back to a text input; lists are
   edited as comma-separated strings (the POST endpoint re-splits them). */
const SET_ENUMS = {
  log_level: ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
  response_language: ["en-US", "ja-JP", "vi-VN", "zh-CN", "it-IT", "ko-KR", "en", "ja", "vi", "zh"],
  deployment_type: ["app", "user"],
};

// Review-pipeline sub-sections, in display order. "output" is the fallback.
const SET_REVIEW_CHUNK_KEYS = new Set([
  "enable_large_pr_chunking", "max_number_of_calls",
  "semantic_chunking", "chunk_prior_findings_summary",
]);
const SET_REVIEW_SUB_ORDER = ["chunking", "business", "verification", "learnings", "output"];

function reviewSubgroups(fields) {
  const buckets = { chunking: [], business: [], verification: [], learnings: [], output: [] };
  for (const f of fields) {
    const k = f.key;
    if (SET_REVIEW_CHUNK_KEYS.has(k)) buckets.chunking.push(f);
    else if (k.startsWith("business_logic_pass")) buckets.business.push(f);
    else if (k.startsWith("finding_verification")) buckets.verification.push(f);
    else if (k.startsWith("learnings")) buckets.learnings.push(f);
    else buckets.output.push(f);
  }
  return SET_REVIEW_SUB_ORDER.map(id => ({ id, fields: buckets[id] }));
}

const setDisplayVal = (v) => {
  if (Array.isArray(v)) return v.map(x => String(x)).join(", ");
  if (v && typeof v === "object") return JSON.stringify(v);
  return v == null ? "" : String(v);
};

// Canonical comparable/payload form per control kind.
function canonSetting(kind, v) {
  if (kind === "bool") return v === true || String(v).toLowerCase() === "true";
  if (kind === "number") {
    if (v === "" || v == null) return "";
    const n = Number(v);
    return Number.isFinite(n) ? n : String(v);
  }
  return v == null ? "" : String(v);
}

function settingKind(f, meta) {
  const ty = (meta && meta.type) ||
    (typeof f.value === "boolean" ? "boolean"
      : Array.isArray(f.value) ? "list"
      : typeof f.value === "number" ? "number" : "string");
  if (ty === "boolean") return "bool";
  if (ty === "number") return "number";
  if (SET_ENUMS[f.key]) return "select";
  return "text";
}

function settingControlHtml(f, meta, kind, writable, label, hint) {
  if (!writable) return `<span class="set-val">${fmtVal(f.value)}</span>`;
  const disp = setDisplayVal(f.value);
  if (kind === "bool") {
    const on = f.value === true || String(f.value).toLowerCase() === "true";
    return `<label class="set-sw" title="${esc(hint)}"><input type="checkbox" ${on ? "checked" : ""} aria-label="${esc(label)}"><span class="set-track" aria-hidden="true"></span></label>`;
  }
  if (kind === "number" && (disp === "" || Number.isFinite(Number(disp)))) {
    return `<input class="set-input" type="number" step="any" value="${esc(disp)}" aria-label="${esc(label)}">`;
  }
  if (kind === "select") {
    const opts = SET_ENUMS[f.key].slice();
    if (disp && !opts.includes(disp)) opts.unshift(disp);
    return `<select class="set-input set-select" aria-label="${esc(label)}">` +
      opts.map(o => `<option value="${esc(o)}"${o === disp ? " selected" : ""}>${esc(o)}</option>`).join("") +
      `</select>`;
  }
  return `<input class="set-input" type="text" spellcheck="false" value="${esc(disp)}" aria-label="${esc(label)}" title="${esc(hint)}">`;
}

function settingRowHtml(f, meta) {
  const writable = !(meta && meta.writable === false);
  const kind = settingKind(f, meta);
  const ckind = kind === "bool" ? "bool" : kind === "number" ? "number" : "text";
  const orig = esc(String(canonSetting(ckind, setDisplayVal(f.value))));
  const label = settingLabel(f.key, meta);
  const hintKey = "set.hint." + f.key;
  const hint = I18N.en[hintKey] ? t(hintKey) : "";
  const badge = `<span class="set-ovr" title="${esc(t("set.overridden"))}"${f.overridden ? "" : " hidden"}>●</span>`;
  return `<div class="set-row" data-key="${esc(f.key)}" data-ckind="${ckind}" data-orig="${orig}">
    <div class="set-meta"><span class="set-name">${esc(label)}${badge}</span>
      <span class="set-key">${esc(f.key)}</span>
      ${hint ? `<span class="set-hint">${esc(hint)}</span>` : ""}</div>
    <div class="set-ctl">${settingControlHtml(f, meta, kind, writable, label, hint)}</div>
  </div>`;
}

function settingsCardHtml(g, meta, names) {
  const fields = g.fields || [];
  const ovr = fields.filter(f => f.overridden).length;
  const rows = f => `<div class="set-rows">${f.map(x => settingRowHtml(x, meta)).join("")}</div>`;
  const body = g.section === "review"
    ? reviewSubgroups(fields).map(s => s.fields.length
        ? `<div class="set-sub">${esc(t("set.sub." + s.id))}</div>${rows(s.fields)}` : "").join("")
    : rows(fields);
  return `<section class="panel set-card" id="set-${esc(g.section)}">
    <div class="panel-head"><span class="panel-title">${esc(names[g.section] || g.section)}</span>
      <span class="panel-note set-ovr-note">${ovr ? esc(t("set.overrides", { n: ovr })) : ""}</span>
      <span class="panel-actions">
        <span class="faint set-count"></span>
        <button type="button" class="btn btn-ghost btn-sm set-discard" disabled>${t("set.discard")}</button>
        <button type="button" class="btn btn-primary btn-sm set-save-card" disabled>${t("set.save_changes")}</button>
        <span class="faint set-msg"></span>
      </span></div>
    <div class="panel-body">${body || empty(t("empty.settings"))}</div></section>`;
}

function llmPanelHtml(llm) {
  const envLocked = llm.source === "env";
  const keyHint = llm.api_key_set
    ? t("llm.key_set", { hint: llm.api_key_hint || "…" })
    : t("llm.key_unset");
  const srcNote = envLocked ? ` <span class="faint">· ${esc(t("llm.src_env"))}</span>` : "";
  const row = (name, key, ctl, hint) => `<div class="set-row">
    <div class="set-meta"><span class="set-name">${esc(name)}</span>
      <span class="set-key">${esc(key)}</span>
      ${hint ? `<span class="set-hint">${esc(hint)}</span>` : ""}</div>
    <div class="set-ctl">${ctl}</div></div>`;
  return `<section class="panel panel-solid" id="llm-panel" data-orig-base="${esc(llm.api_base || "")}">
    <div class="panel-head"><span class="panel-title">${esc(t("llm.title"))}</span>
    <span class="panel-note">${esc(t("llm.note"))}</span></div>
    <div class="panel-body">
      <div class="set-rows">
        ${row("api_base", "openai.api_base",
          `<input id="llm-base" class="set-input" type="text" spellcheck="false"
            value="${esc(llm.api_base || "")}" placeholder="https://…" aria-label="api_base">`,
          t("set.hint.api_base"))}
        ${row("api_key", "openai.api_key",
          `<input id="llm-key" class="set-input" type="password" autocomplete="off"
            placeholder="${esc(keyHint)}" aria-label="api_key" ${envLocked ? "disabled" : ""}>`,
          t("llm.key_hint"))}
      </div>
      <div class="set-editbox" id="llm-actions">
        <button class="btn btn-primary btn-sm llm-save">${t("set.save")}</button>
        <button class="btn btn-ghost btn-sm llm-clear"
          ${llm.api_key_set && !envLocked ? "" : "disabled"}>${t("llm.clear_key")}</button>
        <span class="faint set-msg" id="llm-msg"></span>${srcNote}
      </div>
    </div></section>`;
}

async function postLlm(payload) {
  const r = await fetch(API + "/llm", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(payload),
  });
  const d = await r.json().catch(() => ({}));
  return { ok: r.ok, data: d };
}

async function saveLlmConfig() {
  const panel = $("#llm-panel"); if (!panel) return;
  const msg = $("#llm-msg");
  const base = ($("#llm-base") || {}).value ?? "";
  const key = ($("#llm-key") || {}).value ?? "";
  const payload = {};
  // Only send api_base when edited — the GET value may be userinfo-masked.
  if (base.trim() !== (panel.dataset.origBase || "")) payload.api_base = base.trim();
  if (key) payload.api_key = key;
  if (!Object.keys(payload).length) {
    if (msg) msg.textContent = t("llm.no_change");
    return;
  }
  try {
    const { ok, data: d } = await postLlm(payload);
    if (!ok) {
      const text = d.error || t("set.save_fail");
      toast(text, "err");
      if (msg) msg.textContent = text;
      return;
    }
    toast(t("llm.saved"), "ok");
    await loadSettings();
  } catch (e) {
    toast(t("set.save_fail"), "err");
  }
}

async function clearLlmKey() {
  const msg = $("#llm-msg");
  try {
    const { ok, data: d } = await postLlm({ clear_api_key: true });
    if (!ok) {
      const text = d.error || t("set.save_fail");
      toast(text, "err");
      if (msg) msg.textContent = text;
      return;
    }
    toast(t("llm.cleared"), "ok");
    await loadSettings();
  } catch (e) {
    toast(t("set.save_fail"), "err");
  }
}

/* ---------- settings dirty-state / save ---------- */
function readSetCtl(row) {
  const el = row.querySelector(".set-ctl input, .set-ctl select");
  if (!el) return null;
  return el.type === "checkbox" ? el.checked : el.value;
}

function rowIsDirty(row) {
  const cur = readSetCtl(row);
  if (cur == null) return false;
  return String(canonSetting(row.dataset.ckind || "text", cur)) !== row.dataset.orig;
}

function refreshSetCard(card) {
  let dirty = 0;
  card.querySelectorAll(".set-row[data-key]").forEach(row => {
    const d = rowIsDirty(row);
    row.classList.toggle("dirty", d);
    if (d) dirty++;
  });
  const save = card.querySelector(".set-save-card");
  const dis = card.querySelector(".set-discard");
  const cnt = card.querySelector(".set-count");
  if (save) save.disabled = !dirty;
  if (dis) dis.disabled = !dirty;
  if (cnt) cnt.textContent = dirty ? t("set.unsaved", { n: dirty }) : "";
}

function onSetFieldInput(e) {
  const row = e.target.closest && e.target.closest(".set-row");
  if (!row) return;
  const card = row.closest(".set-card");
  if (card) refreshSetCard(card);
}

function discardSetCard(card) {
  card.querySelectorAll(".set-row[data-key]").forEach(row => {
    const el = row.querySelector(".set-ctl input, .set-ctl select");
    if (!el) return;
    const orig = row.dataset.orig || "";
    if (el.type === "checkbox") el.checked = orig === "true";
    else el.value = orig;
    row.classList.remove("dirty");
  });
  refreshSetCard(card);
}

function updateOvrNote(card) {
  const note = card.querySelector(".set-ovr-note");
  if (!note) return;
  const n = [...card.querySelectorAll(".set-ovr")].filter(o => !o.hidden).length;
  note.textContent = n ? t("set.overrides", { n }) : "";
}

async function saveSettingsCard(card) {
  const msg = card.querySelector(".set-msg");
  const payload = {};
  card.querySelectorAll(".set-row[data-key]").forEach(row => {
    const cur = readSetCtl(row);
    if (cur == null) return;
    const canon = canonSetting(row.dataset.ckind || "text", cur);
    if (String(canon) !== row.dataset.orig) payload[row.dataset.key] = canon;
  });
  const keys = Object.keys(payload);
  if (!keys.length) {
    if (msg) msg.textContent = t("llm.no_change");
    return;
  }
  try {
    const r = await fetch(API + "/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      const bad = [...(d.unknown_keys || []), ...(d.secret_keys || [])].join(", ");
      const text = (d.error || t("set.save_fail")) + (bad ? " — " + bad : "");
      toast(text, "err");
      if (msg) msg.textContent = text;
      return;
    }
    const applied = Object.keys(d.applied || {});
    toast(t("set.saved", { key: applied.join(", ") || keys.join(", ") }), "ok");
    // commit the new baseline only for keys the server actually applied
    card.querySelectorAll(".set-row[data-key]").forEach(row => {
      if (!applied.includes(row.dataset.key)) return;
      const cur = readSetCtl(row);
      if (cur != null) row.dataset.orig = String(canonSetting(row.dataset.ckind || "text", cur));
      const o = row.querySelector(".set-ovr");
      if (o) o.hidden = false;
      row.classList.remove("dirty");
    });
    refreshSetCard(card);
    updateOvrNote(card);
    if (msg) msg.textContent = "";
  } catch (e) {
    toast(t("set.save_fail"), "err");
    if (msg) msg.textContent = t("set.save_fail");
  }
}

function onSettingClick(e) {
  const llmSave = e.target.closest(".llm-save");
  if (llmSave) { saveLlmConfig(); return; }
  const llmClear = e.target.closest(".llm-clear");
  if (llmClear) { clearLlmKey(); return; }
  const saveCard = e.target.closest(".set-save-card");
  if (saveCard) {
    const card = saveCard.closest(".set-card");
    if (card) saveSettingsCard(card);
    return;
  }
  const discard = e.target.closest(".set-discard");
  if (discard) {
    const card = discard.closest(".set-card");
    if (card) discardSetCard(card);
  }
}

/* ---------- Stream ---------- */
function renderLogs() {
  view.innerHTML = head(t("page.logs"), t("page.logs.note")) +
    `<div class="stream">
      <div class="stream-bar">
        <input id="log-filter" type="search" placeholder="${esc(t("lg.filter_ph"))}" aria-label="${esc(t("lg.filter_aria"))}" title="${esc(t("tip.log_filter"))}">
        <label title="${esc(t("tip.autoscroll"))}"><input type="checkbox" id="log-autoscroll" checked> ${t("lg.follow")}</label>
        <button class="btn btn-ghost btn-sm" id="log-pause" title="${esc(t("tip.log_pause"))}">${morphSvg(logPaused ? MORPH.play : MORPH.pause)}<span>${t(logPaused ? "lg.resume" : "lg.pause")}</span></button>
        <div class="stream-counts" id="log-counts"></div>
      </div>
      <div class="stream-body" id="log-body"><div class="faint" style="color:var(--text-3)">${t("lg.connecting")}</div></div>
    </div>`;
  $("#log-filter").oninput = applyLogFilter;
  $("#log-pause").onclick = togglePause;
  startSSE();
}

let logPaused = false, logLines = [];
function startSSE() {
  const body = $("#log-body"); if (!body) return;
  body.innerHTML = "";
  sse = new EventSource(ROOT + "api/v1/logs/stream");
  sse.onopen = () => setConn("ok");
  sse.onerror = () => setConn("err");
  sse.onmessage = (ev) => {
    sseAlive = true;
    logLines.push(ev.data);
    if (logLines.length > 2000) logLines.splice(0, logLines.length - 2000);
    appendLogLine(body, ev.data);
    updateLogCounts();
  };
}
function closeSSE() { if (sse) { sse.close(); sse = null; } sseAlive = false; }
function togglePause() {
  logPaused = !logPaused;
  const b = $("#log-pause");
  if (!b) return;
  const lbl = b.querySelector("span");
  if (lbl) lbl.textContent = t(logPaused ? "lg.resume" : "lg.pause");
  morphTo(b.querySelector(".morph-ico path"), logPaused ? MORPH.play : MORPH.pause, "snappy",
    logPaused ? MORPH.pause : MORPH.play);
}
function appendLogLine(body, text) {
  if (logPaused) return;
  const div = document.createElement("div");
  div.className = "log-line";
  const m = text.match(/\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b/);
  div.innerHTML = m
    ? `<span class="lv lv-${m[1]}">${m[1]}</span>${esc(text.slice(0, m.index))}${esc(text.slice(m.index + m[1].length))}`
    : esc(text);
  body.appendChild(div);
  while (body.children.length > 1500) body.removeChild(body.firstChild);
  if ($("#log-autoscroll")?.checked !== false) body.scrollTop = body.scrollHeight;
  applyLogFilter();
}
function applyLogFilter() {
  const q = ($("#log-filter")?.value || "").toLowerCase();
  document.querySelectorAll("#log-body .log-line").forEach(el => {
    el.classList.toggle("filtered-out", q && !el.textContent.toLowerCase().includes(q));
  });
}
function updateLogCounts() {
  const el = $("#log-counts"); if (!el) return;
  let err = 0, warn = 0;
  for (const l of logLines.slice(-500)) {
    if (/\bERROR\b|\bCRITICAL\b/.test(l)) err++;
    else if (/\bWARNING\b/.test(l)) warn++;
  }
  el.innerHTML = `<span class="c-err">${t("lg.errs", { n: err })}</span><span class="c-warn">${t("lg.warns", { n: warn })}</span><span>${t("lg.lines", { n: logLines.length })}</span>`;
}

/* ---------- command palette (⌘K) ---------- */
let _pal = null, _palItems = [], _palSel = 0;

function paletteItems() {
  const items = [];
  for (const k of ["overview", "reviews", "stats", "eval", "benchmark", "wiki", "scan", "logs", "settings"])
    items.push({ label: t("nav." + k), hint: "#/" + k, run: () => { location.hash = "#/" + k; } });
  items.push({ label: t("act.refresh"), hint: "R", run: () => route() });
  items.push({ label: t("act.lang"), hint: lang.toUpperCase(),
    run: () => { const s = $("#lang"); s.value = lang === "en" ? "vi" : "en"; s.dispatchEvent(new Event("change")); } });
  items.push({ label: t("act.retrigger_all"), hint: "", run: retriggerAllInbox });
  items.push({ label: t("kbd.help"), hint: "?", run: toggleKbd });
  for (const g of _rvInbox.slice(0, 30))
    items.push({ label: `${g.repo} #${g.pr}`, hint: "PR", run: () => { location.hash = rvHref(g.repo, g.pr); } });
  return items;
}
function fuzzyScore(q, s) {
  q = q.toLowerCase(); s = String(s).toLowerCase();
  let i = 0, score = 0;
  for (const ch of s) {
    if (ch === q[i]) { score += i === 0 ? 3 : 1; i++; if (i >= q.length) return score; }
  }
  return -1;
}
function ensurePalette() {
  if (_pal) return _pal;
  const wrap = document.createElement("div");
  wrap.className = "pal-wrap"; wrap.hidden = true;
  wrap.innerHTML = `<div class="pal" role="dialog" aria-modal="true">
    <input class="pal-input" type="text" autocomplete="off" spellcheck="false">
    <div class="pal-list" role="listbox"></div>
    <div class="pal-foot"></div></div>`;
  document.body.appendChild(wrap);
  const input = wrap.querySelector(".pal-input");
  input.addEventListener("input", renderPalList);
  input.addEventListener("keydown", onPalKey);
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) closePalette(); });
  _pal = { wrap, input, list: wrap.querySelector(".pal-list"), foot: wrap.querySelector(".pal-foot") };
  return _pal;
}
function openPalette() {
  const p = ensurePalette();
  p.input.placeholder = t("pal.ph");
  p.input.setAttribute("aria-label", t("pal.open"));
  p.foot.textContent = t("pal.hint");
  p.wrap.hidden = false;
  _palItems = paletteItems(); _palSel = 0;
  p.input.value = "";
  renderPalList();
  setTimeout(() => p.input.focus(), 0);
}
function closePalette() { if (_pal) _pal.wrap.hidden = true; }
function renderPalList() {
  const p = _pal; if (!p) return;
  const q = p.input.value.trim();
  let items = _palItems.map((it, idx) => ({ it, idx, s: fuzzyScore(q, it.label + " " + it.hint) }));
  items = q ? items.filter(x => x.s >= 0).sort((a, b) => b.s - a.s || a.idx - b.idx) : items;
  items = items.slice(0, 12);
  if (_palSel >= items.length) _palSel = Math.max(0, items.length - 1);
  p.list.innerHTML = items.length ? items.map((x, i) =>
    `<div class="pal-item${i === _palSel ? " sel" : ""}" role="option" data-i="${i}">
      <span class="pal-label">${esc(x.it.label)}</span>
      <span class="pal-hint mono">${esc(x.it.hint)}</span></div>`).join("")
    : `<div class="pal-empty">${esc(t("pal.empty"))}</div>`;
  p.list._items = items;
  p.list.querySelectorAll(".pal-item").forEach(el =>
    el.addEventListener("mousedown", (e) => { e.preventDefault(); runPalItem(el.dataset.i); }));
}
function runPalItem(i) {
  const it = _pal && _pal.list._items && _pal.list._items[i];
  if (!it) return;
  closePalette();
  it.it.run();
}
function onPalKey(e) {
  const items = (_pal && _pal.list._items) || [];
  if (e.key === "ArrowDown") { e.preventDefault(); _palSel = Math.min(items.length - 1, _palSel + 1); renderPalList(); }
  else if (e.key === "ArrowUp") { e.preventDefault(); _palSel = Math.max(0, _palSel - 1); renderPalList(); }
  else if (e.key === "Enter") { e.preventDefault(); runPalItem(_palSel); }
  else if (e.key === "Escape") { e.preventDefault(); closePalette(); }
}
$("#palette-btn")?.addEventListener("click", openPalette);

/* ---------- keyboard shortcuts ---------- */
const SECTION_KEYS = { "1": "overview", "2": "reviews", "3": "stats", "4": "eval",
                       "5": "benchmark", "6": "logs", "7": "settings" };
const G_KEYS = { o: "overview", r: "reviews", s: "stats", e: "eval",
                 b: "benchmark", l: "logs", t: "settings" };
let _gPending = false, _gTimer = null;

function goSection(name) {
  if (titles[name]) location.hash = "#/" + name;
}

let _kbd = null;
function ensureKbd() {
  if (_kbd) return _kbd;
  const wrap = document.createElement("div");
  wrap.className = "pal-wrap kbd-wrap"; wrap.hidden = true;
  wrap.innerHTML = `<div class="pal kbd" role="dialog" aria-modal="true">
    <div class="kbd-head"></div>
    <div class="kbd-list"></div></div>`;
  document.body.appendChild(wrap);
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) closeKbd(); });
  _kbd = { wrap, head: wrap.querySelector(".kbd-head"), list: wrap.querySelector(".kbd-list") };
  return _kbd;
}
function kbdRows() {
  return [
    ["⌘K / Ctrl K", t("pal.open")],
    ["?", t("kbd.help_toggle")],
    ["/", t("kbd.filter_focus")],
    ["1 – 6", t("kbd.tabs")],
    ["G + letter", t("kbd.go")],
    ["J / K · Enter", t("kbd.inbox_nav")],
    ["R", t("act.refresh")],
    ["Esc", t("kbd.close")],
  ];
}
function openKbd() {
  const k = ensureKbd();
  k.head.textContent = t("kbd.title");
  k.list.innerHTML = kbdRows().map(([keys, label]) =>
    `<div class="kbd-row"><span class="kbd-keys mono">${esc(keys)}</span><span class="kbd-label">${esc(label)}</span></div>`).join("");
  k.wrap.hidden = false;
}
function closeKbd() { if (_kbd) _kbd.wrap.hidden = true; }
function toggleKbd() {
  if (_kbd && !_kbd.wrap.hidden) closeKbd(); else openKbd();
}
$("#kbd-btn")?.addEventListener("click", toggleKbd);

/* ---------- chrome ---------- */
function tickClock() { const el = $("#clock"); if (el) el.textContent = new Date().toLocaleTimeString([], { hour12: false }); }
function refreshView() {
  route();
  flashIcon($("#refresh .morph-ico path"), MORPH.refresh, 800);
}
$("#refresh").onclick = refreshView;
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && (e.key === "k" || e.key === "K")) {
    e.preventDefault();
    if (_pal && !_pal.wrap.hidden) closePalette(); else openPalette();
    return;
  }
  const palOpen = _pal && !_pal.wrap.hidden;
  const kbdOpen = _kbd && !_kbd.wrap.hidden;
  if (e.key === "Escape") {
    if (palOpen) closePalette();
    else if (kbdOpen) closeKbd();
    return;
  }
  if (palOpen) return;                       // palette owns the keyboard
  if (kbdOpen) { if (e.key === "?") toggleKbd(); return; }
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  const inField = /input|textarea|select/i.test(tag);
  if (_gPending) {
    _gPending = false; clearTimeout(_gTimer);
    const dest = inField ? null : G_KEYS[String(e.key).toLowerCase()];
    if (dest) { e.preventDefault(); goSection(dest); return; }
  }
  if (inField || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "?") { e.preventDefault(); toggleKbd(); return; }
  if (e.key === "/") {
    const f = document.getElementById("rv-filter") || document.getElementById("log-filter");
    if (f) { e.preventDefault(); f.focus(); f.select && f.select(); }
    return;
  }
  if (rvInboxActive() && (e.key === "j" || e.key === "k" || e.key === "Enter")) {
    if (e.key === "Enter") {
      // Don't steal Enter from a focused control (retrigger button, link…).
      const ae = document.activeElement;
      const interactive = ae && /^(BUTTON|A|SUMMARY|SELECT|TEXTAREA)$/.test(ae.tagName);
      if (interactive || (ae && ae.isContentEditable)) return;
      e.preventDefault();
      if (_rvFocus >= 0) rvOpenFocused();
    } else {
      e.preventDefault();
      rvMoveFocus(e.key === "j" ? 1 : -1);
    }
    return;
  }
  if (SECTION_KEYS[e.key]) { e.preventDefault(); goSection(SECTION_KEYS[e.key]); return; }
  if (e.key === "g" || e.key === "G") {
    _gPending = true;
    clearTimeout(_gTimer);
    _gTimer = setTimeout(() => { _gPending = false; }, 900);
    return;
  }
  if (e.key === "r" || e.key === "R") refreshView();
});
/* ---------- dashboard events (queue-change SSE) ----------
   /api/dashboard/events emits "queue" whenever the dispatch queue mutates;
   poke the active view's loader instead of waiting out the poll interval.
   Auxiliary stream: errors stay silent (polls remain the fallback). */
let _dashSSE = null, _dashPokeTimer = null;
function startDashEvents() {
  if (_dashSSE) return;
  try {
    _dashSSE = new EventSource(API + "/events");
    _dashSSE.addEventListener("queue", () => {
      clearTimeout(_dashPokeTimer);
      _dashPokeTimer = setTimeout(() => {
        if (document.getElementById("ov-queue")) loadOverviewData();
        else if (document.getElementById("rv-inbox")) loadReviews();
      }, 400);
    });
  } catch (e) { _dashSSE = null; }
}

tickClock(); clockTimer = setInterval(tickClock, 1000);
startDashEvents();
route();
setInterval(() => { if (!sseAlive && !pollTimer) setConn("err"); }, 30000);
