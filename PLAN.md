# Token & Performance Optimization Plan

Source: 6-agent research program (token hot-path, prompt assembly, caching, latency, web perf, eval cost) + Lead verification.
Goal: reduce token spend and latency **without quality loss**. Every item needs test/eval proof.

## P0 — Proven token/latency waste (verified in code)

### P0.1 Chunked review re-sends full `repo_context` per chunk
- Evidence: `pr_reviewer.py:1011` builds `repo_context` once into `self.vars`; `:3466` `copy.deepcopy(self.vars)` per chunk; `pr_reviewer_prompts.toml:56-61` renders `{{ repo_context }}` every call.
- Caps: REPO KNOWLEDGE 16k chars (~4k tok) + TEAM FEEDBACK 1.5k + PROJECT CONTEXT 3k ≈ ~5k tok wasted per extra chunk.
- Fix: strip/dedup `repo_context` for chunks after the first, or move to system prompt if provider caches it. Must preserve first-chunk context and fallback rebuild path.
- Files: `pr_agent/tools/pr_reviewer.py`, maybe `pr_agent/algo/chunk_context.py`.

### P0.2 Finding verifier sends FULL diff per batch
- Evidence: `pr_reviewer.py:2415` passes `self.patches_diff`; `finding_verifier.py:865` normalizes once; `:504` embeds full `diff_context` in every batch user prompt.
- Fix: per-batch diff containing only files/hunks with findings in that batch (keep surrounding context lines).
- Files: `pr_agent/algo/finding_verifier.py` (+ tests).

### P0.3 Seven context attaches run sequentially
- Evidence: `pr_reviewer.py:3163-3169` — shino_context, repo_knowledge, team_learnings, repo_instructions, static_triage, path_instructions, custom_rules are independent I/O.
- Fix: `asyncio.gather` (they are sync methods → wrap in `asyncio.to_thread` or run in executor; must preserve vars writes and exception behavior — fail-open per attach).
- Files: `pr_agent/tools/pr_reviewer.py`.

### P0.4 Eval judge called for clean cases
- Evidence: `evals/runner.py` judges every case incl. `severity: none` expecting 0 findings.
- Fix: deterministic bypass — clean case + 0 findings → auto PASS, skip judge LLM call.
- Files: `evals/runner.py` (+ tests).

## P1 — Cache extensions

| Item | Where | Key / TTL |
|---|---|---|
| Repo knowledge static parts (PROJECT CONTEXT, route hints) | `repo_knowledge.py` | repo+HEAD, ~1h |
| GitHub comments/settings/files fetch dedup | `github_provider.py` | repo+PR+SHA, 60–300s |
| Dashboard analytics recompute | `dashboard.py` | review_runs.jsonl mtime |
| Repo context file fetch | `repo_context.py` / provider | (repo, path, sha), 300s |

## P2 — Dashboard/web perf

- `?findings=summary` on `/api/dashboard/runs` (inbox default), `?compact=true` on `/analytics`, `?patches=` on `/pr`
- Row-level updates or reduced innerHTML rebuilds; exponential backoff on unchanged polls
- `defer` on script tags, nginx gzip + cache headers for static assets

## P3 — Eval advanced

- Judge verdict cache `SHA256(ground_truth + output + model)`
- Smart retry: transient-only retries in judge
- Reuse existence-check index cache inside eval subprocesses

## Execution rules

- Branch: `feat/token-perf-opt` off `main`.
- Ownership-disjoint agents; `pr_reviewer.py` items (P0.1+P0.3) in ONE agent to avoid conflicts.
- Proof per item: targeted pytest + eval smoke run where applicable; full suite green at end.
- No destructive commands; no quality reduction (no prompt schema trimming).
