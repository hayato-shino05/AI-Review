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
