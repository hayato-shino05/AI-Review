# Audit Sweep — systematic optimization/upgrade scan (multi-agent)

Branch: `feat/audit-sweep` (from main @ 96d2245)

## Goal
Scan every subsystem for optimization, upgrade, bug, dead-code, and
test-gap opportunities — then implement the worthwhile ones in batches.
All work via orchestrated subagents; lead only coordinates + integrates.

## Phase A — parallel audit agents (read-only, zone per agent)

| Agent | Zone | Focus |
|---|---|---|
| A1 | `pr_agent/algo/` (~45 modules) | perf, token waste, bugs, dead code, duplicated logic |
| A2 | `pr_agent/tools/pr_reviewer.py` + tools/* | same; file is ~4.7k lines — look for extraction/dup |
| A3 | `pr_agent/servers/` (dashboard, providers, webhooks) | perf, auth/security, N+1, missing validation |
| A4 | `pr_agent/agent/`, `cli.py`, `settings/`, prompts TOML | orchestration waste, config defaults, prompt bloat |
| A5 | `evals/` (runner, judge, compare, corpus, alert) | eval quality gaps, metric blind spots, flakiness |
| A6 | `web/` (feature/*, core) | UX gaps, perf, a11y, dead code, i18n holes |
| A7 | `tests/` + repo hygiene | coverage gaps on critical paths, TODOs, stale docs |

Each agent returns: findings ranked by impact/effort with file:line
evidence, [measured]/[inferred] labels, and explicit "do NOT touch"
constraints (secrets files, public contracts).

## Phase B — triage
Dedup + rank findings; split into implementation batches by file
ownership (no two agents on same files).

## Phase C — implementation rounds
Per batch: implement → pytest tests/ + node --check → commit.
Gate: suite >= 1160 passed.

## Phase D — closeout
Docs sync (README/SKILL.md), final report, merge decision to user.
