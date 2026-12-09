# AtoZ Rounds v3 — Autonomous Upgrade Program

Branch: `feat/atoz-rounds-v3` (from `main` @ 12dd74f)
Protocol: `/atoz` — user directive "tự điều hành, làm toàn bộ"; Gate-1 interview waived,
contract derived from objective. Prior program: `docs/plans/completed/atoz-rounds-v2.md`.

## Contract

- **Objective:** Research-driven upgrade of shino-review (AI-Review): new features inspired by
  Augment Code + current competitor landscape, eval/benchmark upgrades, dashboard UI/UX
  improvements, performance — executed in 5 autonomous rounds with subagent fan-out.
- **Done means:** each round lands tested code on this branch; final `pytest tests/` ≥
  baseline with 0 regressions; `node --check` clean on web JS; eval smoke tier shows no
  quality regression (recall/FP/judge vs baseline); README/SKILL.md synced; closing report
  with [measured] evidence.
- **Out of scope:** merge to main, VPS deploy, git push (unless asked), `.claude/` harness
  changes, new paid external service dependencies, breaking config defaults.
- **Constraints:** backward-compatible config defaults; `web/feature/<area>/` layout;
  pytest is the native suite; evidence labels on all claims; secrets files stay uncommitted-local.

## Baseline (Gate 2)

- `python -m pytest tests/ -q` → **1119 passed**, 1 warning (pre-existing pydantic deprecation) in 37.27s [measured]

## Rounds

| Round | Focus | Status |
|---|---|---|
| 0 | Research: Augment Code + competitor delta + internal gap inventory + eval/benchmark + UX audit | in progress |
| 1 | Feature batch A — highest-value review-pipeline features | pending |
| 2 | Feature batch B + dashboard UI/UX | pending |
| 3 | Eval / benchmark / analytics upgrades | pending |
| 4 | Fix pass + test hardening + performance | pending |
| 5 | Final optimize + docs sync + full verification | pending |

## Research tracks (Round 0)

- T1 Augment Code: what their review/agent product does that maps to a PR-review bot
- T2 Competitor delta: what CodeRabbit/Greptile/Cubic/Korbit/Ellipsis shipped recently that v2 missed
- T3 Internal inventory: current capability map + gaps after Phase 1-3 + atoz-v2
- T4 Eval/benchmark: upgrade paths for evals/ (corpus, judge, metrics, regression gates)
- T5 Dashboard UX: audit web/ against modern ops-dashboard patterns

## Delivered (Rounds 1-3, commits on this branch)

- `c10285a` — per-directory instruction cascade (`_dir_instructions_block`,
  max 6 dirs / ~6KB) + root candidates widened to 8
  (.cursorrules, copilot-instructions.md, context.md). Greptile/Augment parity.
- `d8052ae` — dashboard `tokens.per_stage` aggregation + "Tokens by stage"
  chart in shared token panel; `stage_tokens` whitelisted through
  `_normalize_run` so `/api/dashboard/runs` exposes it.
- `67e4d92` — evals: `avg_tokens_per_case` gate metric (max, tol 3000) +
  run-level `summary.stage_tokens` aggregate; no-llm schema parity.

Verification: `pytest tests/ -q` → 1130 passed; `node --check` clean on
edited JS. Baseline note: new gate metric is skipped until
`baseline.json` is regenerated via `--update-baseline` on next real run.
