# AtoZ Feature Backlog — AI-Review overhaul

Date: 2026-12-04 · Branch: `feat/atoz-overhaul` · Status: research backlog (no code changes)

> **Status update 2026-12-06** (main @ `12b08e8`): nearly all P0s and several
> P1s have since shipped across the overhaul rounds — see below. This file is
> kept as the historical research record; `docs/marketplace-readiness.md` is
> the live ops checklist.
>
> **Done since this backlog was written:**
> - P0-1 run store ✅ (`review_run_store.py`, enriched w/ findings+score+author+triage)
> - P0-2 log rotation ✅ (`log/__init__.py`, verified live: pr-agent.log.1 rotated)
> - P0-3 eval CI gate ✅ (`eval.yml` nightly cron + `--check-baseline`)
> - P0-4 delta review ✅ (`delta_review_enabled=true` pilot live)
> - P0-5 resolve threads ✅ (`resolve_review_threads` wired in pr_reviewer)
> - P0-6 failure alerting ✅ (`failure_alerts.json` + throttled notice)
> - P0-7 PR inbox ✅ + review detail route + diff viewer + ⌘K palette
> - P0-8 eval run button ✅ (`POST /api/dashboard/eval/run`)
> - P0-9 repo instructions ✅ (`.shino-review.json` + repo-context ingestion)
> - P0-10 settings write ✅ (whitelisted `POST /api/dashboard/settings`)
> - P1-1 finding detail ✅ (PR detail page: content/reasoning/suggestion/confidence)
> - P1-2 analytics ✅ (per-repo/author/model/command/outcome + resolution + CSV)
> - P1-4 status check ✅ per-repo via `.shino-review.json "statusCheck"`
> - P1-5 corpus ✅ 24→31 hard cases + bug_class labels + config snapshots in history
> - New (BugBot-parity round): merge-readiness score 0–5, `/review deep|fast`,
>   oncePerPr, `/remember`+`/fp` (ACL-gated), PR size caps, linguist-generated
>   exclusion, memory/learnings viewer, error-rate chart, j/k nav
> - Marketplace: P0-1/P0-2/P0-5 code done; P0-3/P0-6 docs drafted
>   (`docs/privacy-policy.md`, `docs/marketplace-listing.md`); P0-4 path
>   sanitization done, uninstall-deletion flow documented (manual)
>
> **Still open:** P1-3 auto-approve (needs risk-field calibration), P1-6
> threshold sweep, P1-7/P1-8 (Outdated Rate metric exists in logs; one-click
> fix commit not built), P2 items.

Scope: map modern AI-review products (Cubic 2.0, Greptile, Copilot code review, CodeRabbit,
Ellipsis, Baz, plus long-tail: LiveReview, Codacy, CodeAnt, Kodus, Kuaishou/BitsAI/huawei
academic systems) against what this fork already ships, and turn the gaps into
well-scoped backlog items. Evidence base: `PLAN.md`, `Todo.md`,
`research/benchmark-p3-final.md` (4 head-to-head rounds vs Cubic),
`research/candidates.md`, `research/tools-deep-dive.md`,
`research/cubic-2.0-architecture.md`, `research/semantic-gap-research.md`, and direct
code audit of `github_app.py`, `dashboard.py`, `web/`, `evals/`, `algo/`.

## What we already have (do not re-propose)

- Review pipeline: chunked review → `finding_verifier` (on by default) → severity
  classification → inline comments with state marker (`review_finding_state.py`
  already tracks RESOLVED/DISMISSED across pushes).
- Repo-context stack: `repo_knowledge.py`, `existence_check.py` (deterministic
  file/column/route/shape checks), `crossfile_context` (opt-in), callee depth-2,
  API ROUTE CONTEXT, token-budget shedding, repo index disk cache.
- Opt-in/inert features awaiting decisions: `business_logic_review.py` (times out
  on free tier — benchmark round 4), `repo_learnings.py` (built, awaiting prod
  data), `static_triage.py` (needs systemd PATH smoke test), `model_routing.py`
  (disabled, no cost benefit on free tier), `review_dimensions` (REFUTED
  default-on), pre-existing tier (opt-in).
- Ops: coalescing scheduler, queued-ack reactions, retrigger failure notices,
  check-run lifecycle for auto commands, webhook delivery dedup, dashboard
  (Now/Reviews/Eval/Benchmark/Stream/Settings, VI/EN i18n), eval harness
  (runner + case_runner + LLM judge + hard corpus 14 cases + history),
  Prometheus/OTel telemetry hooks.
- Known live gap: `pr-agent.log` is **125 MB** and unbounded; dashboard Settings
  is read-only; Reviews tab parses log lines rather than structured run data;
  eval.yml is manual-only.

## Free-tier constraint (applies to everything below)

Primary model + OpenRouter `:free` fallbacks through 9Router. Evidence from
benchmark round 4: a ~15k-token single call times out at 300s on the free tier;
trivial prompts answer in ~3s. Therefore any feature whose design requires a
second full LLM pass per PR (`business_logic_review`, agentic pull-context,
micro-agent splits) is **not viable at current model tier** and is marked
accordingly. Cheap LLM calls, deterministic checks, and infra work are unaffected.

---

## P0 — do now (high value, low risk, no model-tier dependency)

### P0-1. Structured review-run store (foundation for inbox/analytics/findings UI)
- **What**: persist one JSON record per completed/failed review run (repo, PR,
  sha, duration, model used, finding count by severity, verifier stats, outcome)
  to `repo_memory/runs/<repo>__<pr>.jsonl` or a single `runs.jsonl`, written at
  the same point `init_run_details`/`command_failed` lifecycle ends.
- **Evidence**: dashboard Reviews tab (`web/app.js renderReviews`) and activity
  feed scrape the 125 MB log text (`dashboard.py:_parse_log_events`); no
  structured per-PR truth exists, so "PR inbox", analytics, and finding detail
  pages are impossible without this. `run_details.py` already collects verdicts.
- **Surface**: `pr_agent/algo/run_details.py`, `pr_agent/servers/github_app.py`
  (`_perform_auto_commands_github` finally block), new `algo/review_run_store.py`,
  `dashboard.py` endpoints.
- **Effort**: M · **Deps**: none · **Acceptance**: after any `/review`, a JSONL
  record exists with correct fields; dashboard reads it without parsing logs;
  unit test covers malformed-write fail-open.

### P0-2. Log rotation for `pr-agent.log`
- **What**: cap/rotate the service log — either loguru `rotation=`/`retention=`
  sink or systemd `StandardOutput=append:` + `logrotate`/copytruncate in
  `deploy/`. Dashboard `_log_path()` and `scripts/log_panel.py` must follow the
  active file.
- **Evidence**: `pr-agent.log` = 125,182,413 bytes (verified `ls -la`), grows
  unbounded; dashboard tail-reads 512 KB per poll so rotation is safe.
- **Surface**: `pr_agent/log/__init__.py` `setup_logger`, `deploy/pr-agent.service`,
  `scripts/log_panel.py`, `dashboard.py:_log_path`.
- **Effort**: S · **Deps**: none · **Acceptance**: file never exceeds configured
  cap across a deploy cycle; dashboard Stream tab still shows live lines; no log
  loss during rotation (copytruncate or reopen handling).

### P0-3. Eval regression gate in CI
- **What**: make `.github/workflows/eval.yml` run on a schedule (nightly cron)
  plus `workflow_dispatch`, and fail the job when `recall_rate`/`false_positives`
  regress vs `evals/baseline.json` (or vs previous history run) beyond a
  threshold. Cheap structural specs can gate on `push` to main.
- **Evidence**: `evals/baseline.json` exists but nothing consumes it;
  `eval.yml` is `workflow_dispatch` only; PLAN.md's core rule is "proof-gated"
  yet nothing enforces regression automatically.
- **Surface**: `.github/workflows/eval.yml`, `evals/runner.py` (add `--check-baseline`
  exit code), `evals/baseline.json`.
- **Effort**: S–M · **Deps**: self-hosted `ai-review` runner (already required) ·
  **Acceptance**: a deliberately degraded corpus case fails the workflow; a
  green run uploads history artifact as today.

### P0-4. Incremental/delta review on `synchronize`
- **What**: on push, re-review only hunks added since the last reviewed sha and
  re-verify only still-open findings (mark fixed ones RESOLVED via existing
  `review_finding_state` reconcile). Fall back to full review when the delta is
  large or state is missing.
- **Evidence**: competitor parity — Cubic "reviews only the incremental changes"
  (docs.cubic.dev), CodeRabbit per-push unseen-commits, Bito incremental,
  GitLab Duo Flow follow-ups. Our `push_commands` re-reviews the whole PR every
  push — wasteful on free-tier quota and the #1 source of repeated-comment
  noise complaints in this product category.
- **Surface**: `github_app.handle_push_trigger_for_new_commits`,
  `algo/pr_processing.py` (diff scoping), `algo/review_finding_state.py`
  (already computes resolved set), `pr_reviewer.py`.
- **Effort**: M · **Deps**: P0-1 helpful for last-reviewed-sha tracking ·
  **Acceptance**: push with 1 new hunk produces a review covering only that
  hunk + a "previous findings" section; corpus case proves no recall loss on
  the delta; resolved findings stop re-posting.

### P0-5. Resolve GitHub review threads for fixed findings
- **What**: when `review_finding_state` marks a finding RESOLVED on a new head,
  call GitHub GraphQL `resolveReviewThread` for the corresponding inline
  comment thread (best-effort, fail-open).
- **Evidence**: CodeRabbit automatic-approvals docs explicitly describe
  "resolves addressed threads" on new push — this is table stakes for thread
  hygiene. We already compute the resolved set internally; we just don't act
  on GitHub.
- **Surface**: `algo/review_finding_state.py` (expose thread ids — check
  `comment_identity.py`), `git_providers/github_provider.py` (new
  `resolve_review_thread`), `pr_reviewer.py` publish path.
- **Effort**: M · **Deps**: thread-id persistence in state marker (verify
  `comment_identity.py` stores it; if not, add) · **Acceptance**: on a fix
  push, the original inline thread shows "Resolved" on GitHub; failure to
  resolve never blocks the review.

### P0-6. Alerting on repeated review failures
- **What**: count consecutive failures per repo/PR/model in the run store
  (P0-1); after N (e.g. 3) failures, post ONE throttled notice on the PR and/or
  invoke `evals/alert.py`-style notification. Also expose failure counters on
  `/api/dashboard/overview`.
- **Evidence**: user pain — round-3/4 logs show free-model quota exhaustion
  causing silent retrigger failures; `_publish_retrigger_failure` exists but
  only fires per-event with no aggregation; a repo stuck in a failure loop is
  invisible today.
- **Surface**: `algo/review_run_store.py` (P0-1), `github_app.py`
  (`_publish_retrigger_failure` → aggregate), `dashboard.py:overview`.
- **Effort**: S–M · **Deps**: P0-1 · **Acceptance**: 3 consecutive failures →
  single notice, no spam on 4th/5th; dashboard shows failure count + last error.

### P0-7. PR inbox view (Cubic-style list)
- **What**: new dashboard tab "Inbox": table of recently reviewed/active PRs —
  repo, PR#, title, state (queued/running/done/failed), findings by severity,
  last review time, link to GitHub. Data from P0-1 store + live `_pr_review_locks`.
- **Evidence**: Cubic's core UX is a PR inbox with per-PR review status and
  finding counts; our Reviews tab only shows raw log events. This is the
  single most visible "product" gap vs competitors.
- **Surface**: `web/index.html` nav, `web/app.js` new route, `dashboard.py`
  `/api/dashboard/inbox`.
- **Effort**: M · **Deps**: P0-1 · **Acceptance**: inbox lists PRs with correct
  status within one review cycle; VI/EN strings added; empty-state handled.

### P0-8. Run-eval button on dashboard
- **What**: `POST /api/dashboard/eval/run` spawns `evals/runner.py --dry-run`
  (or a fast spec subset) as a background subprocess; progress/exit surfaced
  on Eval tab + Stream.
- **Evidence**: eval is the project's proof mechanism (PLAN.md rule) but
  requires SSH + manual command; operators can't trigger it from the console.
- **Surface**: `dashboard.py` (new POST, whitelist, subprocess with timeout),
  `web/app.js` Eval tab button, `evals/runner.py` (already CLI-driven).
- **Effort**: S–M · **Deps**: none (localhost-only API already) · **Acceptance**:
  button runs eval, result row appears in Eval history; concurrent-run guard;
  no shell injection (arg list, not string).

### P0-9. Custom per-repo review instructions file
- **What**: ingest a repo-local instructions file (`.pr-agent-review.md`,
  `REVIEW.md`, or extend `.pr_agent.toml`/AGENTS.md handling) into
  `extra_instructions`/`apply_review_upgrade` per repo.
- **Evidence**: competitor parity — Greptile `greptile.json`/`.greptile` rules,
  Ellipsis `.ellipsis/code-review.yaml` named agent sessions, Cubic context
  files (README/AGENTS.md auto-ingested, P3.16 partially done via
  `repo_context` files ingestion). Teams need "ignore generated files", "our
  auth pattern is X" style rules; today the only lever is global secrets config.
- **Surface**: `pr_agent/servers/review_upgrade.py` (`apply_review_upgrade`),
  `algo/repo_knowledge.py` (P3.16 ingestion point), `algo/skills_loader.py`.
- **Effort**: S–M · **Deps**: none · **Acceptance**: repo with the file gets its
  rules in the prompt (verify via eval spec or prompt capture); missing file =
  zero behavior change; size-capped.

### P0-10. Settings write-path (whitelisted, non-secret keys only)
- **What**: `POST /api/dashboard/settings` accepting only keys in an explicit
  allowlist of non-secret config (timeouts, flags, `num_max_findings`,
  `business_logic_pass_enabled`, `learnings_enabled`, `response_language`…),
  writing to a `settings.local.toml` override layer rather than `.secrets.toml`;
  audit-log every change.
- **Evidence**: Settings tab is explicitly read-only (`index.html` title:
  "Effective configuration (read-only)"); every toggle today requires editing
  secrets + restart. Several P0/P1 features above are config-gated and can't be
  piloted without this.
- **Surface**: `dashboard.py` (new POST + allowlist + atomic write),
  `config_loader` (verify override precedence — note Todo T3 discovery that
  `settings_prod/.secrets.toml` loads AFTER root and overrides keys),
  `web/app.js` settings form.
- **Effort**: M · **Deps**: must resolve the secrets-override ordering issue
  first, else writes silently lose · **Acceptance**: whitelisted key persists
  across restart and takes effect; secret-shaped keys rejected with 400;
  `.secrets.toml` never written.

---

## P1 — next (valuable, needs the P0 foundation or a decision)

### P1-1. Finding detail pages + verifier provenance on dashboard
- **What**: per-finding view: severity, file:line, `**Why:**` reasoning,
  confidence, verifier verdict (confirmed/refuted/insufficient), repo evidence
  cited, learnings context. Source: P0-1 run store extended to embed the parsed
  findings list (bounded size).
- **Evidence**: P3.12 reasoning+confidence and P3.15 verifier repo-evidence are
  live but invisible after posting; operators can't audit *why* a finding
  survived — the exact thing Cubic's reasoning logs enable.
- **Surface**: `dashboard.py` (`/api/dashboard/findings?repo=&pr=`),
  `web/` new view or expandable rows, `algo/run_details.py`.
- **Effort**: M · **Deps**: P0-1 · **Acceptance**: every published finding is
  inspectable with its verifier verdict; refuted findings visible for tuning.

### P1-2. Analytics rollups (reviews/day, findings by severity/repo, model health)
- **What**: aggregate endpoints + charts: reviews per day, findings by
  severity/repo/model, verifier drop-rate, failure rate, queue wait time,
  fallback-model usage (from circuit_state + run store).
- **Evidence**: no aggregate view exists — `dashboard.py` exposes raw queues
  and log tails only; model-health signal (which fallback carried load) is
  scattered across `repo_memory/.circuit_state.json` and logs.
- **Surface**: `dashboard.py` new `/api/dashboard/analytics`, `web/` charts
  (vanilla JS/SVG, no new deps), P0-1 store.
- **Effort**: M · **Deps**: P0-1, P0-6 · **Acceptance**: 7/30-day rollups render;
  numbers reconcile with run store count.

### P1-3. Auto-approve policy for low-risk PRs
- **What**: re-enable the commented-out `auto_approve_logic` behind strict
  gates: repo opt-in flag, `risk_level`/`merge_recommendation` fields on,
  zero P0/P1 findings, verifier-confirmed only, author allowlist optional,
  size cap. Approve via existing `git_provider.auto_approve()`.
- **Evidence**: competitor parity — Greptile auto-approve (clean 5/5 + risk
  cap), CodeRabbit automatic approvals (all threads resolved + risk limits),
  Cubic auto-approval, LiveReview RADAR-style risk triage. `risk_level` schema
  fields exist but are off (`require_merge_recommendation=false` conservative
  default from ops hygiene).
- **Surface**: `pr_reviewer.py:auto_approve_logic` (line ~2706, currently
  commented call site at ~466), `github_app.py` post-review hook,
  `configuration.toml` new flags.
- **Effort**: M · **Deps**: risk-assessment fields proven on corpus first
  (Todo T6 calibration pending); P0-10 for per-repo flag · **Acceptance**: a
  seeded clean low-risk PR gets approved; any P1 or unverified finding blocks;
  default OFF everywhere.

### P1-4. Review result as a real status check
- **What**: extend the existing `_start_auto_command_check_run` mechanism so
  the review check run's conclusion reflects outcome severity (success =
  reviewed clean or only P3; failure = infra error; neutral/action_required =
  blocking findings), optionally `publish_as_check_run` gated per repo.
- **Evidence**: check runs already exist for auto commands
  (`_AUTO_COMMAND_CHECK_RUNS`) but the review's *verdict* isn't a check —
  branch protection can't require "AI review passed". Competitors all expose
  a merge-gating signal.
- **Surface**: `github_app.py` (`_finish_auto_command_check_run`),
  `github_provider.py` check-run methods, `pr_reviewer.py` outcome.
- **Effort**: M · **Deps**: needs a stable "blocking findings" signal from the
  run (severity.py + verifier kept-set) · **Acceptance**: check run conclusion
  matches published findings; draft/opt-out repos unaffected.

### P1-5. Golden corpus expansion + judge calibration
- **What**: (a) grow `review_cases_hard.json` toward AACR-Bench-style coverage
  (their recipe: AI-assisted annotation + human/expert verification → +285%
  latent-defect coverage); (b) add per-dimension labels (accuracy /
  hallucination / actionability already in judge) and a small human-labeled
  subset to measure judge agreement; (c) record per-arm results so A/B runs are
  comparable (`evals/history` already stores runs — add arm metadata).
- **Evidence**: baseline P1 recall is 3/5 on the hard corpus — misses are real
  (CF-SIG-01, EC-ROUTER-01, DIM-UI-01); judge is a single free-tier LLM call
  with no calibration evidence; Todo T1 "Outdated Rate" and T6 calibration
  still open.
- **Surface**: `evals/corpus/`, `evals/judge.py`, `evals/runner.py`,
  `evals/case_runner.py`.
- **Effort**: M (ongoing) · **Deps**: none · **Acceptance**: corpus ≥25 cases
  covering all seeded bug classes; judge-vs-human agreement measured on ≥10
  labeled cases and reported in history.

### P1-6. Per-finding confidence/severity calibration pass
- **What**: sweep confidence thresholds per finding category on the expanded
  corpus (Uber uReview pattern; Todo T6 open); wire `num_max_findings`
  documentation sync (real value is 3, docs said 6).
- **Evidence**: flat 0.4 gate exists; rubric-anchored confidence was REFUTED
  (anchors collapse to 0.9) but per-category thresholds were never swept.
- **Surface**: `finding_verifier.py`, `severity.py`, `evals/runner.py`.
- **Effort**: S–M · **Deps**: P1-5 corpus · **Acceptance**: threshold table
  chosen by corpus sweep, documented; no recall loss at fixed FP budget.

### P1-7. Outdated Rate metric (suggestion adoption)
- **What**: join posted findings with commits after merge; mark a finding
  "addressed" if its lines changed or its fingerprint disappears; report
  adoption rate per repo/model in analytics.
- **Evidence**: BitsAI-CR's production metric (26.7% Go adoption); Greptile/
  Graphite accept-rate flywheel; `review_fingerprints`/`comment_identity.py`
  already give stable finding identity — the join is the missing piece.
- **Surface**: `algo/review_fingerprint.py`, `algo/comment_identity.py`,
  `github_provider.py` (commit/line lookup), dashboard analytics.
- **Effort**: M · **Deps**: P1-2 · **Acceptance**: metric computed for ≥1 real
  merged PR end-to-end; shown on Eval/analytics tab.

### P1-8. Suggested fixes → one-click fix commit/PR
- **What**: wire existing `pr_code_suggestions` machinery so a reviewer (or
  `@bot fix` comment) can apply a finding's suggested fix as a commit on the PR
  branch (GitHub "commit suggestion" already renders ```suggestion fences;
  the upgrade is agent-applied multi-file fixes).
- **Evidence**: Cubic "Fix with cubic" background agents; CodeRabbit Fix All;
  Greptile Fix All button; Baz merger agent. Our `/improve` exists as a
  separate command — unifying it as a finding action is parity.
- **Surface**: `tools/pr_code_suggestions.py`, `tools/pr_reviewer.py` comment
  actions, `github_app.py` comment-command routing.
- **Effort**: M–L · **Deps**: eligibility/permission checks on who can trigger;
  P0-1 for finding linkage · **Acceptance**: opt-in repos only; fix commits
  reference the finding; never pushes to protected branches.

### P1-9. Language-aware review polish (VI)
- **What**: verify `response_language=vi` produces consistent VI findings with
  English technical terms; add a VI eval judge calibration check (judge prompt
  is already Vietnamese); dashboard i18n already VI/EN — extend strings for new
  tabs.
- **Evidence**: `monitor.py` shows `lang: vi` default; judge prompt is in
  Vietnamese; no evidence findings are actually Vietnamese end-to-end.
- **Surface**: `settings/*.toml` (`response_language`), `evals/judge.py`,
  `web/app.js` i18n table.
- **Effort**: S · **Deps**: none · **Acceptance**: spot-check 3 prod reviews —
  finding bodies in VI, code/identifiers in EN; judge scores consistent.

---

## P2 — future / blocked on constraints

### P2-1. Business-logic second pass re-enable path
- **What**: `business_logic_review.py` is built and chunked (P6.1) but disabled:
  free-tier models time out even on ~15k-token calls (benchmark round 4,
  APITimeoutError 300s). Keep `enabled=false`; revisit only with a paid/faster
  `business_logic_pass_model` or a much smaller scoped prompt.
- **Evidence**: Cubic's remaining lead is exactly this class (functional
  UX/business-flow: pagination selection loss, per-item vs batch, returned-loan
  buttons) — benchmark-p3-final rounds 2–4.
- **Surface**: `algo/business_logic_review.py`, `configuration.toml` flags.
- **Effort**: decision + re-benchmark (M) · **Deps**: model tier change ·
  **Acceptance**: on a fast model, pass completes <120s and catches ≥1 seeded
  business-flow bug on corpus without raising FP.

### P2-2. Agentic pull-context verifier (the real Cubic-gap closer)
- **What**: extend `finding_verifier` so top findings get one bounded
  file-read/search turn (deterministic tools, not free-form agent loop) to
  confirm/refute semantic claims — the OpenAI 49%-high-impact stat and Greptile
  v3 multi-hop evidence both point here.
- **Evidence**: `research/semantic-gap-research.md` P3.15; Cubic context-pull
  architecture; our deterministic hops cap at depth-2.
- **Surface**: `algo/finding_verifier.py`, `algo/verifier_repo_context.py`,
  new bounded tool layer over `_RepoIndex`/clone cache.
- **Effort**: L · **Deps**: P0-1, repo index maturity; **free-tier risk**:
  extra LLM turns may time out — needs the same fail-open budget as current
  verifier · **Acceptance**: on REPOCTX-01-style cases, verifier resolves
  semantic claims current mode marks INSUFFICIENT_EVIDENCE; no wall-time
  regression >20%.

### P2-3. TREX-style runtime validation
- **What**: sandboxed app boot + browser flow test for high-risk frontend PRs.
- **Evidence**: Baz verification agent, Greptile TREX — the only proven way to
  catch UI-state bugs (our exact remaining gap class).
- **Effort**: XL · **Verdict**: infeasible on this infra today (needs per-repo
  env specs, browser runtime, minutes-scale budget vs free-tier review SLA).
  Revisit if a paid model + runner host materialize.

### P2-4. Multi-role/micro-agent review split
- **What**: Cubic-style Planner/Security/Duplication/Editorial parallel passes.
- **Evidence**: cubic-2.0-architecture.md; Kuaishou multi-role; iCodeReviewer
  mixture-of-prompts (F1 63.98%).
- **Effort**: L · **Verdict**: defer — our dimension-specialized pass was
  REFUTED default-on (EC-ROUTER-01 regression) and ensemble passes=3 was
  REFUTED for recall; role-split is unproven here and multiplies free-tier
  timeout exposure. Only revisit with per-feature A/B infra (P0-3/P1-5) and a
  faster model.

### P2-5. Marketplace listing readiness
- **What**: `handle_marketplace_webhooks` is a deliberate no-op (logs only);
  listing needs: privacy policy, webhook-event handling review, listing
  metadata, setup flow docs, maybe user-token fallback removal.
- **Evidence**: GitHub App Marketplace requirements; current handler comment
  says forged requests "can only poison logs" — acceptable but must be
  re-validated against listing checklist.
- **Surface**: `github_app.py:handle_marketplace_webhooks`, `deploy/`, docs.
- **Effort**: S–M (mostly docs/metadata) · **Deps**: none · **Acceptance**:
  marketplace webhook events handled per GitHub docs; listing submitted.

### P2-6. Multi-repo fairness / global concurrency cap
- **What**: `_pr_review_locks` serializes per PR but there is no global bound —
  N repos × M PRs can saturate the event loop's LLM concurrency. Add a bounded
  semaphore + per-repo cap with queue-depth metrics (ties into P0-6/P1-2).
- **Evidence**: ops risk, not yet observed in pain; coalescing handles per-PR
  floods only.
- **Surface**: `github_app.py` dispatch, `dashboard.py` queue endpoint.
- **Effort**: S–M · **Deps**: P0-6 metrics · **Acceptance**: configured cap
  enforced; excess triggers queue (not drop) with visible depth.

### P2-7. Restart safety / in-flight review resume
- **What**: deploy.sh SIGTERMs and waits for drain, but a review killed mid-LLM
  call leaves no resumable state; webhooks during the gap rely on GitHub retry.
  Persist in-flight run context (P0-1 store) so a restart can mark the run
  FAILED and optionally auto-retrigger once.
- **Evidence**: deploy.sh comments document graceful drain; Todo T8 restart
  safety partially covered; no checkpoint exists.
- **Surface**: `deploy/deploy.sh`, `github_app.py`, P0-1 store.
- **Effort**: M · **Deps**: P0-1, P0-6 · **Acceptance**: killed run recorded as
  failed; optional single auto-retrigger; no duplicate reviews after restart
  (delivery dedup already helps).

### P2-8. Pre-PR fast check tier
- **What**: Devin SWE-check-style cheap local check before PR opens.
- **Evidence**: tools-deep-dive Devin two-tier; trivial-triage experiment was
  net-negative on small diffs (opt-in only).
- **Effort**: M · **Verdict**: low priority — no local-CLI surface exists in
  this deployment; would need a separate client.

### P2-9. Cross-repo / related-PR retrieval
- **What**: Graphite-style related-PRs + Copilot cross-repo context.
- **Evidence**: candidates.md C2/C3; Greptile cross-repo context.
- **Effort**: L · **Verdict**: defer — single-digit repos today; revisit when
  repo count grows.

### P2-10. Ticket-aware validation (issue AC traceability)
- **What**: Qodo-style check that PR satisfies linked issue acceptance criteria.
- **Evidence**: Todo backlog; `ticket_pr_compliance_check.py` tool exists —
  needs wiring into review path + eval case.
- **Effort**: M · **Deps**: issue-body enrichment (A7 in candidates) ·
  **Acceptance**: PR with linked issue gets AC-coverage section; corpus case
  proves detection of missing AC.

---

## Explicitly rejected / not proposed

- **TREX/browser E2E, full agentic tool-loop, multi-agent debate** — evidence
  against or infra-prohibitive (candidates.md §E; free-tier timeouts measured).
- **Structured reasoning JSON schema, dimension specialists default-on,
  ensemble passes>1, diff restructuring** — already REFUTED/INCONCLUSIVE on our
  stack (PLAN.md proof branches); do not re-propose without new evidence.
- **model_weak second-family verifier** — kept as opt-in note only; same-family
  blind spot documented (wave-2 evidence) but unsetting was a user requirement.

## Suggested sequencing

1. **Wave A (P0 infra)**: P0-1 run store → P0-2 log rotation → P0-3 eval gate →
   P0-6 alerting. Unblocks everything else.
2. **Wave B (P0 product)**: P0-4 delta review → P0-5 thread resolve → P0-7 inbox
   → P0-8 eval button → P0-9 repo instructions → P0-10 settings write.
3. **Wave C (P1)**: P1-1 finding pages → P1-2 analytics → P1-3 auto-approve
   (after risk-field calibration) → P1-4 status check → P1-5/6/7 eval flywheel.
4. **Wave D (P2)**: only with model-tier or infra changes.
