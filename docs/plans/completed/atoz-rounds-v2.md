# AtoZ Rounds v2 — Autonomous Upgrade Program

Branch: `feat/atoz-rounds-v2` (from `main` @ 27acad4)
Protocol: `/atoz` — user waived Gate-1 interview ("tự điều hành"); contract derived from objective.

## Contract

- **Objective:** Research-driven full upgrade of shino-review: new + upgraded features across review pipeline, ops dashboard, eval/benchmark, and UX — executed in 5 autonomous rounds.
- **Done means:** each round lands tested code on this branch; final `pytest tests/` ≥ baseline 911 passed with 0 regressions; `node --check` clean on all web/feature JS; README/SKILL.md synced; report with [measured] evidence.
- **Out of scope:** VPS deploy, PR creation/merge, git push (unless asked), changes to `.claude/` harness, new external service dependencies.
- **Constraints:** preserve existing config defaults (backward compat); follow `web/feature/<area>/` layout; pytest is the native suite; evidence labels on all claims.

## Baseline (Gate 2)

- `python -m pytest tests/ -x -q` → **911 passed** in 26.15s [measured]
- `gh auth status` → authenticated as hayato-shino05 [measured]
- Host telemetry: unknown → heavy work serialized.

## Rounds

| Round | Focus | Status |
|---|---|---|
| 0 | Research: capability inventory + competitor gap analysis + UX audit | done |
| 1 | Feature batch A — highest-value pipeline/review gaps | done |
| 2 | Feature batch B + dashboard UI/UX polish | done |
| 3 | Eval / benchmark / analytics upgrades | done |
| 4 | Fix pass + test hardening + performance | done |
| 5 | Final optimize + docs sync + full verification | in progress |

## Gap analysis (Round 0 complete — refocused on Graphite parity per user)

User directive: prioritize **Graphite (Agent/Diamond)** parity; other competitors already researched.

### What Graphite has that maps to shino-review
- **Issue categories** (logic bugs / edge cases / security / performance / accidental commits) → new `category` field on findings + per-category dashboard breakdown
- **Acceptance metrics** (issues found → accepted/led to code changes, acceptance rate over time, per-category, downvote rate) → aggregate over existing addressed-detection + reaction learnings → analytics + stats UI
- **Custom rules + exclusions** (natural-language, per-repo, with effectiveness metrics) → `.shino-review.json` `customRules`/`exclusions` + prompt injection + optional per-rule tagging
- **Comment feed** (all comments, filter by category, code snippets + fixes) → upgrade stats all-findings table with category column/filter
- **Review status on PR** (Running/Completed/Not running, size cap) → commit-status quality gate (R1.3)
- **Graphite Chat** (ask questions about the PR grounded in codebase) → `/ask` PR command
- **One-click suggested fixes** → already have ```suggestion blocks; fix_prompt field (R1.2) extends to agent handoff

### Round 1 — review quality & PR UX — DONE (944 passed)
- R1.1 Reproduction/trigger explanation per finding — DONE (`reproduction` field, prompt + inline/summary render, run-store detail)
- R1.2 Per-finding "fix prompt" block — DONE (`fix_prompt` field, `<details>` fixer block on inline comments)
- R1.3 Quality-gate commit status — DONE pre-existing: `ai-review/shino` context via `review_status_check_enabled` / `.shino-review.json` `statusCheck` (verified wired end-to-end)
- R1.4 `/tests` PR command — DONE (`PRGenerateTests`, `/tests` `/test` `/unittest`, `num_tests_max=3`)
- R1.5 Reaction learning — DONE (`reaction_learnings.py` poll → `kind="reaction"` learnings; wired into comment-event dispatch, 5-min/repo throttle, fail-open)
- Extra: `.shino-review.json` `customRules`/`exclusions` → `_attach_custom_rules` repo_context injection (R2.3 pulled forward)

### Round 2 — Graphite parity core — DONE (commit bee2de2)
- R2.1 Finding `category` field — DONE (prompt Literal schema, optional model field, inline `· category` + `<sub>Category:</sub>`, run-store whitelist, stats category column/filter)
- R2.2 Acceptance-rate analytics — DONE (`acceptance_trend` per-day from run `outdated` metric, `findings_by_category`, `reactions` pos/neg from learnings; stats Acceptance panel)
- ~~R2.3 `.shino-review.json` customRules + exclusions → prompt injection~~ DONE (Round 1)
- R2.4 `/ask` PR command — DONE (`_attach_repo_context` injects `collect_repo_knowledge` block into questions)
- R2.5 Comment feed — DONE (category column + filter)
- R2.6 UX fixes — DONE (contrast #808080, skeleton shimmer + reduced-motion, toast anim, errBox retry, breadcrumbs, i18n kbd)

### Round 3 — eval / benchmark / analytics — DONE (commits 8b87fab, b63be7c)
- R3.1 Acceptance-rate metric — DONE (R2.2 acceptance_trend)
- R3.2 Eval upgrades — DONE (per-case `cost_usd`/`model`/`judge_usage` via run-details footer; bidirectional flaky detection vs prior run; `tier` field + `--tier`/`--model` CLI; `tier_stats` in summary)
- R3.3 Model comparison — DONE (`evals/compare.py` merges run JSONs → markdown cost/quality table; `--model` flag)
- R3.4 Analytics — DONE (latency p50/p90/p95, tokens+cost per PR; time-to-first-review skipped — no PR-opened timestamp in run records)

### Round 4 — fix + test + perf — DONE
- 972 tests pass [measured]; flaky `repo_review_config_test` confirmed stable standalone
- `_wiki_payload` 60s TTL cache (was O(repo) tree walk up to 3×/request)
- Dashboard eval ledger surfaces `tier_stats` + `flaky_count`
- `node --check` clean on all 21 feature JS files [measured]

### Round 5 — docs + final verification — DONE
- README.md + SKILL.md v2.5.0 synced for all AtoZ features
- Full pytest 972 passed; node --check clean; plan close-out
