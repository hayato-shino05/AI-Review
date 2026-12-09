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
| 2 | Feature batch B + dashboard UI/UX polish | in progress |
| 3 | Eval / benchmark / analytics upgrades | pending |
| 4 | Fix pass + test hardening + performance | pending |
| 5 | Final optimize + docs sync + full verification | pending |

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

### Round 2 — Graphite parity core
- R2.1 Finding `category` field (prompt + schema + render + dashboard column)
- R2.2 Acceptance-rate analytics: addressed/total over time, per-category, downvote rate → `/analytics` + stats UI
- ~~R2.3 `.shino-review.json` customRules + exclusions → prompt injection~~ DONE (Round 1)
- R2.4 `/ask` PR comment command (diff+repo-grounded Q&A)
- R2.5 Comment feed: category filter + column in stats findings table
- R2.6 UX fixes already applied: contrast, skeleton shimmer, toast anim, errBox retry, breadcrumbs, i18n key fixes (me)

### Round 3 — eval / benchmark / analytics
- R3.1 Acceptance-rate metric (addressed vs ignored) per repo → analytics + stats UI
- R3.2 Eval upgrades: per-case token/cost, flaky surfacing, corpus difficulty tiers
- R3.3 Benchmark: model comparison runs (same corpus, cost/quality table)
- R3.4 Analytics: latency percentiles, cost per PR, time-to-first-review

### Round 4 — fix + test + perf
- Regression fixes, new-module tests, dashboard endpoint caching, JS perf

### Round 5 — docs + final verification
- README/SKILL sync, full pytest + node --check + UI smoke, plan close-out
