# CodeRabbit parity research

Source: docs.coderabbit.ai (review-commands reference, configuration V2/V3
reference, path-filters guide, reduce-noise guide). Researched 2026-12.

## Command surface (`@coderabbitai …`)

| Command | What it does | Portable? |
|---|---|---|
| `review` | Incremental review of new commits | ✅ have `/review` + delta_review |
| `full review` | Re-review everything, ignore prior comments | ✅ map to `/review full` bypassing delta |
| `pause` / `ignore` | Stop auto reviews on this PR | ✅ deterministic state file |
| `resume` | Restart auto reviews (+ catch-up incremental) | ✅ same state file |
| `resolve` | Resolve all bot review threads | ✅ provider has resolve_review_threads |
| `approve` | Resolve threads + approve if auto-approvals on | ⚠️ approval part deferred (P1-3); resolve-only ok |
| `track` / `fixed` | Track a human comment as a finding, verify later | ❌ needs LLM verification loop |
| `fix comments` / `fix-ci` / `resolve merge conflict` / `autofix` / `local commit` / `simplify` / `generate unit tests` / `run <recipe>` | Code-changing agents | ❌ need write-access agents / paid infra |
| `summary` | Regenerate PR summary | ⚠️ our review comment IS the summary; `/review` covers |
| `generate sequence diagram` / `plan` / `generate project vocabulary` | LLM content generation | ❌ LLM cost; vocabulary borderline |
| `/create_issue` | GitLab-only issue creation | ❌ platform-specific |
| pre-merge checks (`run`/`ignore`/`evaluate`) | Configured check gates | ⚠️ needs check framework first |
| `skip post-merge actions` | Checkbox control | ❌ hosted merge-queue feature |
| `configuration` | Show resolved config with provenance | ✅ deterministic dump of .shino-review.json |
| `generate configuration` / `emit path instructions` | Open PR with suggested config | ⚠️ needs PR-creation write path; defer |
| `help` | List commands | ✅ have /help — extend |
| `rate limit` / `rate-limit` / `limits` / `quota` | Review allowance status | ✅ deterministic: circuit_state + run stats |
| `verify` | Browser test run | ❌ hosted browser infra |

Chat (`@handle` free text → Q&A): ❌ LLM cost on free tier; documented only.

## Config surface (`.coderabbit.yaml` / `reviews.*`)

| Key | Semantics | Mapping |
|---|---|---|
| `reviews.profile` = quiet/chill/assertive | Inline-comment verbosity: quiet = critical+major only; chill = crit/major/minor, >20 inline collapses rest; assertive = everything | ✅ alias onto existing `strictness` 1/2/3 + inline caps |
| `reviews.path_filters` | Minimax globs; `!` prefix excludes; bare patterns are includes (allowlist); exclusions always win; case-insensitive | ✅ extend `ignorePatterns` semantics or new `pathFilters` key |
| `reviews.path_instructions` | `[{path: glob, instructions: str}]` per-path rules injected into review context | ✅ append matching instructions to repo_context (we already have repo rules + instructions feeds) |
| `reviews.tools.*` (ast-grep, shellcheck, ruff, biome, eslint…) | Linter/context tools | ✅ partially — static_triage covers ruff/shellcheck/clang; ast-grep could be added later |
| `auto_approvals` / approval risk limits | Auto-approve low-risk PRs | ❌ still deferred (needs risk calibration) |
| `chat` auto-reply | Answer @mentions | ❌ LLM |
| knowledge base / learnings | `@coderabbitai remember`-style | ✅ have /remember + repo_learnings |
| finishing touches / pre-merge checks / summaries / walkthroughs | LLM pipelines | ❌ |
| `inheritance`, org defaults, central config | Multi-layer config | ❌ single-tenant app |

## Gap → implementation plan (this branch)

**Agent A — commands** (`github_app.py`, new `algo/pr_pause_state.py`, help):
1. `/pause`, `/ignore`, `/resume` — per-PR auto-review pause persisted in
   `repo_memory/paused_prs.json` (slug-sanitized keys, same conventions as
   review_run_store). Gates `_perform_auto_commands_github` only; manual
   `/review` always runs. Whole-comment commands like CodeRabbit.
2. `/review full` (and `/full`) — forces full review, bypassing delta scope
   for that run (CodeRabbit `full review` parity).
3. `/rate`, `/rate-limit`, `/limits`, `/quota` — deterministic status:
   circuit-breaker open models + cooldowns, recent run outcomes/counts from
   run store. No LLM.
4. `/config` — dump resolved `.shino-review.json` for the repo as a comment
   (redacted to known keys; "defaults" note when file absent).
5. `/resolve` — resolve this app's open inline review threads via existing
   `resolve_review_threads` (bounded, fail-open, author_association gate like
   learning commands? CodeRabbit allows authors on own PRs — use same
   OWNER/MEMBER/COLLABORATOR gate for safety).
6. `/help` update.

**Agent B — config** (`repo_review_config.py`, `pr_reviewer.py`, tests):
1. `pathInstructions`: `[{path, instructions}]` — for each changed file
   matching the glob, append its instructions block to repo_context
   (bounded: max 10 entries, 2KB each). Fail-open.
2. `pathFilters`: `[{include: [...], exclude: [...]}]` or flat list with `!`
   prefix — evaluated in `is_ignored_path` alongside `ignorePatterns`;
   exclusions always win; include-list present ⇒ allowlist semantics.
3. `profile`: `"quiet"|"chill"|"assertive"` — maps to strictness +
   maxFindings/threshold overrides (quiet≈strict, assertive≈more findings);
   explicit `strictness` wins over `profile`.
4. `.coderabbit.yaml` reader: when `.shino-review.json` absent, look for
   `.coderabbit.yaml`/`.coderabbit.yml` at repo root (local + provider API
   fetch, same cache), parse the subset above (yaml is already a dep).
   Unknown keys ignored with debug log (CodeRabbit V2 behavior).

**Deferred (documented)**: track/fixed, autofix agents, verify, sequence
diagram, plan, vocabulary, chat, pre-merge checks, auto-approvals,
generate-configuration PRs.
