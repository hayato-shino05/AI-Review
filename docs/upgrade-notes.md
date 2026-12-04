# Upgrade Notes — Review Pipeline Hardening Wave

Summary of the review-pipeline upgrade wave for operators. Every item below is
implemented in code; file references are the source of truth.

## Model chain

- Primary: `openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`
- Fallbacks (`.secrets.toml [config].fallback_models`):
  `ernie-5.5-flash-preview:free` → `nemotron-3.5-super-vl:free` →
  `nemotron-3.5-lightning:free` → `nemotron-3-nano-omni-30b-a3b-reasoning:free` →
  `gemma-4-31b-it:free` → `gemma-4-26b-a4b-it:free` (all via the OpenRouter
  gateway at `[openai].api_base`).
- `model_weak` = `nemotron-3-nano-omni-30b-a3b-reasoning:free` — used by the
  finding verifier and other cheap passes.
- `ai_timeout = 180`, `retry_same_model_on_timeout = false`.

## What changed

| Area | Module | Behavior |
|---|---|---|
| Elite instructions on all entry paths | `pr_agent/servers/review_upgrade.py`, hook in `pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command` | `INSTRUCTIONS_VI/JA/EN` (4-tier triage, severity ladder, evidence labels, anti-FP invariants, engine-rendered YAML contract) applied on webhook, `/retrigger`, CLI, and the Rust gateway (which shells out to `pr-agent review`). Learned invariants from `repo_memory/<repo>/feedback.jsonl` are injected sanitized: untrusted label, instruction-override/role-spoof stripping, length caps. |
| Finding verifier | `pr_agent/algo/finding_verifier.py`, wired in `pr_agent/tools/pr_reviewer.py` before structured publish | Second pass on `model_weak`: refute-first rubric, CONFIRMED/REFUTED/INSUFFICIENT_EVIDENCE verdicts, per-finding confidence 0–1, fail-open, 180s total deadline (`finding_verification_*` keys). |
| Confidence gating | `KeyIssuesComponentLink.confidence` (`pr_agent/algo/output_models.py`), `_apply_finding_confidence_gating` (`pr_reviewer.py`) | `[pr_reviewer].finding_confidence_threshold` (0.4) + `finding_confidence_action` (`demote`/`drop`); missing confidence always keeps the finding. |
| Fuzzy dedup | `pr_agent/algo/fuzzy_dedup.py`, `inline_comment_dedup.py` | Same file ±40 lines, token Jaccard ≥ 0.63, ≥ 4 shared tokens; `key_issue` vs `suggestion` fingerprint kinds never cross-suppress; suppressions logged. |
| Diff secret redaction | `pr_agent/algo/diff_redaction.py`, applied in `pr_agent/algo/pr_processing.py` (4 prompt points) + `pr_line_questions.py` | Provider key prefixes, quoted/unquoted secret assignments, Bearer tokens, credentialed connection strings, PEM blocks → `[REDACTED]`; line-count preserving. Disable via `[config].enable_diff_secret_redaction = false`. |
| Skip-unchanged | `pr_agent/algo/review_fingerprint.py` + `pr_reviewer.py` | Content fingerprint of the PR's own diff (hunk headers/context excluded); auto runs skip when unchanged, manual runs never skip (`[pr_reviewer].enable_review_skip`). |
| Persistent circuit breaker | `pr_agent/algo/circuit_state.py` | Per-model breaker state survives process restarts via `$SHINO_CIRCUIT_STATE_FILE` (default `<repo_memory>/.circuit_state.json`); `SHINO_CIRCUIT_PERSIST=0` disables. |
| Repo memory | `pr_agent/algo/repo_memory.py` | Root resolves via `AI_REVIEW_REPO_MEMORY` → repo-relative `repo_memory/` → legacy paths. |
| Chunked reviews | `pr_agent/tools/pr_reviewer.py` + `pr_agent/algo/chunk_context.py` | Sequential chunk loop feeds each chunk an `<already_found_findings>` rolling summary (untrusted-labeled); `semantic_chunking` (default off) keeps import-linked files contiguous; Shino context (path rules, linked issues, suppressions) also applies on the chunked path. |
| Static triage | `pr_agent/algo/static_triage.py` | Standalone linter triage (15 linters), env-gated `SHINO_STATIC_TRIAGE` (default off). **Not yet integrated into the pipeline.** |
| CI gate | `pr_agent/cli.py` | `SHINO_REVIEW_CI_GATE=off|findings|strict` → exit 0/2/8 for `review`/`review_pr`; `SHINO_REVIEW_SCORE_FLOOR` (default 50) for hard fail. Default off. |
| Privacy / retries | `pr_agent/algo/ai_handlers/litellm_ai_handler.py` | OpenRouter `provider.data_collection: deny` by default (`SHINO_OPENROUTER_DATA_COLLECTION=allow|deny`); per-call client retries via `SHINO_LLM_NUM_RETRIES` → `[config].num_retries` → 1. |

## Environment variables (new/operational)

| Variable | Default | Purpose |
|---|---|---|
| `SHINO_REVIEW_CI_GATE` | `off` | `off`/`findings`/`strict` → exit 0/2/8 |
| `SHINO_REVIEW_SCORE_FLOOR` | `50` | Score floor for CI hard fail |
| `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` | OpenRouter data-collection policy |
| `SHINO_LLM_NUM_RETRIES` | config/`1` | Per-call LiteLLM client retries |
| `SHINO_STATIC_TRIAGE` (+ `_TOOLS`, `_TIMEOUT`, `_BUDGET`, `_MAX_FILES`, `_MAX_FINDINGS`, `_PROMPT_CHARS`, `_LINE_TOLERANCE`, `_OVERLAP`) | `off` | Opt-in linter triage (not yet wired) |
| `AI_REVIEW_REPO_MEMORY` | repo `repo_memory/` | Learned-invariant + circuit-state root |
| `SHINO_CIRCUIT_STATE_FILE` | `<repo_memory>/.circuit_state.json` | Circuit-breaker state file |
| `SHINO_CIRCUIT_PERSIST` | enabled | `0` disables persistence |

## Benchmark / eval evidence

- Judged pipeline eval: `evals/runs/2026-11-30-174624/` — `ai-review-pipeline`
  suite 6/6 passed, accuracy 1.0 (precision/recall/F1 1.0), judge model
  `openrouter/nvidia/nemotron-3.5-lightning:free` via `evals/harness_eval.js`.
  Same result in `evals/runs/2026-11-30-170742/`.
- Daily real-pipeline eval: `evals/history/eval-20261130-154045.json` —
  recall_rate 1.0, 0 false positives, average judge score 5.0 (4 cases).
- Structural invariant suites under `evals/specs/` pin the upgrade modules
  (model chain, review hook, verifier, fuzzy dedup, diff redaction, wiring);
  run via the external eval engine referenced by `evals/harness_eval.js`.
- Upgrade-wave benchmark figures reported by the operator: model chain
  2/6 → 7/7 live, planted-bug recall 8/8, verifier false-positive 1 → 0 on the
  guard case. These were manual benchmark runs; the durable artifacts above
  are the reproducible eval records.

## Operational notes

- The verifier and confidence gate fail open everywhere: a verifier error or
  missing confidence never drops a review.
- `enable_diff_secret_redaction = false` in `[config]` is the only opt-out for
  redaction; keep it enabled.
- Skip-unchanged only affects auto-triggered runs; comment `@shino-review
  review` or `/retrigger` to force a fresh pass.
- `SHINO_STATIC_TRIAGE` currently does nothing to published output — the
  module is standalone until it is wired into `pr_reviewer.py`.

---

# 2026-12 AtoZ overhaul

Second wave: ops observability, webhook-side automation, and an eval
regression gate. Everything below ships **default-off or safe-default-on**;
no behavior changes unless you opt in. File references are the source of
truth.

## Ops dashboard (new)

- Vanilla-JS SPA in `web/` served by FastAPI at `/dashboard`
  (`pr_agent/servers/dashboard.py`, mounted in `github_app.py`). JSON API
  under `/api/dashboard/*`: overview, activity, queue, circuits, models,
  runs, analytics, eval (+`eval/run`, `eval/jobs`), benchmarks, settings
  (+`settings/schema`). Live log stream via SSE at `/api/v1/logs/stream`.
- nginx does **not** proxy `/dashboard` or `/api/dashboard` — the console is
  host-local only (SSH tunnel / port forward). `/api/v1/logs/stream` is
  proxied because it lives under `/api/v1/`.
- UI: PR inbox grouped by repo+PR, review detail `#/reviews/<repo>/<pr>`,
  ⌘K command palette, `?` shortcut sheet + `g`+letter/`1`–`6` section
  jumps, EN/VI i18n (~290 keys), settings
  editor, mtime+TTL read caches.
- **Write path**: `POST /api/dashboard/settings` persists whitelisted
  non-secret keys to `repo_memory/dashboard_overrides.toml` — a
  last-precedence Dynaconf layer merged by
  `pr_agent/config_loader.apply_dashboard_overrides`, re-applied live after
  each write (no restart). Secret-shaped keys are rejected even if the file
  is hand-edited.

## New repo_memory artifacts

| File | Writer | Contents |
|---|---|---|
| `review_runs.jsonl` | `pr_agent/algo/review_run_store.py` | One JSON record per completed/failed command run; bounded findings payload; capped at 2000 lines (oldest half dropped on overflow). |
| `failure_alerts.json` | same | Per repo+PR consecutive review-failure streaks; aggregate "review keeps failing" notice at ≥3 failures, throttled to 1/6h per PR. Entries expire after 30d, capped at 500. |
| `delta_state.json` | `pr_agent/algo/pr_processing.py` | Per-PR last-reviewed head SHA watermark for delta review. |
| `dashboard_overrides.toml` | dashboard settings POST | Last-precedence non-secret settings overrides. |
| `auto_approve_state.json` | auto-approve gate | Per-repo approval rate-limit timestamps (1 approval/repo/hour). |
| `eval_jobs/` | dashboard eval endpoints | Async eval job records. |

## Feature flags to review

All in `pr_agent/settings/configuration.toml`; defaults shown.

| Flag | Section | Default | Notes for upgraders |
|---|---|---|---|
| `delta_review_enabled` | `[github_app]` | `false` | File-scoped re-review on `synchronize` via compare API. Fail-open to full review. Enable only if you want cheaper push-triggered reviews; the watermark means the first run after enabling still does a full review. |
| `repo_instructions_enabled` | `[pr_reviewer]` | `true` | **On by default.** Injects repo instruction files (`.shino-review.md`, `.github/shino-review.md`, `AGENTS.md`, `CLAUDE.md`, first match ~8KB) as untrusted `REPO INSTRUCTIONS`. Repos shipping these files will see changed prompts — audit before/after. |
| `resolve_fixed_review_threads` | `[pr_reviewer]` | `true` | **On by default.** Auto-resolves threads carrying our inline comments for findings marked RESOLVED (cap `resolve_fixed_review_threads_max`=20/run). Best-effort GraphQL; failures never block review. |
| `review_status_check_enabled` | `[pr_reviewer]` | `false` | Posts `ai-review/shino` commit status on head SHA. Required GitHub Checks `ai-review/shino` setups should enable this; otherwise required-check configs are unaffected. |
| `outdated_rate_footer_enabled` | `[pr_reviewer]` | `false` | Adds resolved-fraction footer to published reviews. `OUTDATED_RATE` log line is emitted regardless. |
| `fix_commit_enabled` | `[pr_reviewer]` | `false` | Preserves ` ```suggestion ` fences → GitHub native "Commit suggestion" UI. GitHub only; only activates on fences the model already emitted. |
| `auto_approve_enabled` | `[github_app]` | `false` | Conservative: no P0/P1, every finding verifier-CONFIRMED ≤ `auto_approve_max_severity` (`P3`), not draft, allowlist `auto_approve_repos` (empty = all), 1 approval/repo/hour. Failed/skipped/incremental reviews never approve. |

## Log rotation (migration note)

`pr_agent/log/__init__.py` now runs an in-process copytruncate guard on
`pr-agent.log`: 50MB threshold, 3 backups (`pr-agent.log.1`..`.3`), 60s check
interval. If you previously relied on external logrotate for this file,
**disable one of the two rotators** — both truncating the same file is safe
(copytruncate semantics) but wasteful; keep the in-process guard and drop the
logrotate stanza, or set `AI_REVIEW_LOG_MAX_BYTES=0`-style overrides
(`AI_REVIEW_LOG_MAX_BYTES`, `AI_REVIEW_LOG_BACKUPS`,
`AI_REVIEW_LOG_ROTATION_INTERVAL`, `AI_REVIEW_LOG_PATH`) to tune/disable.
Existing `pr-agent.log.1` files from prior manual rotation are picked up as
the newest backup slot.

## Eval upgrades

- `evals/runner.py --check-baseline` / `--update-baseline`: per-metric
  min/max tolerances in `evals/baseline.json["metrics"]`; exit 1 on
  regression beyond tolerance.
- `.github/workflows/eval.yml` runs nightly (cron `17 2 * * *`) on the
  self-hosted `ai-review` runner with `--dry-run --check-baseline` — a
  regressed pipeline now fails the scheduled workflow. `workflow_dispatch`
  supports `mode=no-llm` for parser-only validation that skips the gate.
- Hard corpus: `evals/corpus/review_cases_hard.json` — 24 cases
  (`--corpus` flag); `gen_hard_cases.py` regenerates it.
- `evals/judge.py` evidence cap: a PASS citing no concrete diff evidence is
  capped, tightening judge scores against hallucinated rationales.

## Operational notes

- Dashboard endpoints fail soft: unreadable/missing repo_memory files return
  empty payloads, never 500s.
- `review_runs.jsonl` is append-only with atomic temp-file rewrite on
  truncation; safe to tail/grep while the service runs.
- The settings POST whitelist means dashboard edits can only touch the
  non-secret keys exposed by `settings/schema`; credentials still require
  `.secrets.toml` + restart.
