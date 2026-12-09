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

## Round 1 — Implementation batches (DONE, pushed)

| Commit | Batch | Nội dung |
|---|---|---|
| c97fbb7 | B1 tests+hygiene | 68 security/severity tests mới; gitignore+untrack 138 eval artifacts; archive plans; Todo.md fix |
| 2e54231 | B2 servers | webhook rate limit 120/min/IP, _pr_review_locks atomic, _reaction_poll_last TTL, SSRF allowlist github_polling, ops_panel cap, dead code |
| bd84eb6 | B4 agent/config | settings loop cache, model_weak dup warning, log_level INFO |
| a2efd60 | B3 algo | O(n²)→scan patch delta compare; crossfile/verifier to_thread = no-op (đã off-loop qua _prepare_pr_review) |
| 46e7456 | B5 pr_reviewer | _pr_cfg cache 35+ sites, class→instance state, dead auto_approve_logic, _maybe_auto_approve→to_thread |
| 8367b5c | B7 evals | judge cache key +SECONDARY_MODEL, severity_recall, alert pagination, compare --per-case, judge_usage_estimated |
| e08c5c8 | B6 web | logLines 500, isConnected guards, conn err on partial fail, clearLlmKey confirm, debounce, WCAG --info, i18n warn, diff a11y |

Gate: pytest 1290 passed (baseline 1160), node --check sạch.
Skipped có căn cứ: CLI_MODE "duplicate" (mutually exclusive branches), help_docs config (parked vì security #2445), model defaults (upstream placeholders), lazy tool imports (deferred), litellm shutil (test-asserted).

## Round 2 backlog (chưa làm — refactor lớn)
- pr_reviewer.py extraction ~800 dòng → algo modules (auto_approve, AC traceability, repo instructions, merge-risk, state helpers)
- _prepare_pr_review ~360 dòng split
- BasePRTool cho init pattern duplicated across 4 tools
- Provider dedup: basic-auth + _perform_commands_* across 4 providers → shared helpers
- Exception-swallowing audit (100+ broad excepts — cần triage từng cái)
- Eval: localization metric, per-case significance testing, corpus expansion
- Web: diff file-head virtualization cho PR rất lớn
