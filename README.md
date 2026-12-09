# Shino AI Review (PR-Agent Custom Engine)

Customized Qodo PR-Agent automated AI code reviewer, customized for tri-lingual review (`ja`, `vi`, `en`), GitHub App integration with RS256 token authentication, pixel-perfect benchmark formatting (Greptile PR Body review block + Cubic XML violation review summaries), and a hardened review pipeline: elite tri-lingual review instructions on every entry path, a second-pass finding verifier, confidence gating, fuzzy dedup, prompt-bound secret redaction, skip-unchanged fingerprinting, delta/incremental re-review, per-repo instruction injection, thread auto-resolution, an optional commit-status check, and a CI severity gate. A localhost ops dashboard (`/dashboard/`) exposes run history and PR analytics, eval jobs and benchmarks, persisted per-repo wiki docs, a static codebase scan, settings editing, and a live log stream.

## Overview

Shino AI Review is a GitHub App webhook server built on FastAPI with `uvloop`/`httptools`, backed by a Rust native core (`libshino_native.so`), an OpenRouter `:free` model chain, and a 9Router model gateway. It reviews pull requests using a two-axis isolated audit (Standards vs Spec Conformance), a 3-layer skeptic filter, path-based rules discovery, linked issue context, calibrated confidence scoring, large-PR risk-priority chunking, a generate→verify review loop, and fail-open automation features (auto-approve, suggestion-commit fences, fixed-thread resolution). Reviews are published as persistent GitHub PR reviews with inline comments and an interactive retrigger badge.

## Architecture

- **FastAPI + uvloop/httptools**: async webhook server serving GitHub webhooks at `/api/v1/github_webhooks` and the `/retrigger` endpoint, run under gunicorn on port 3000 and proxied by nginx on port 80.
- **Ops Dashboard** (`web/` + `pr_agent/servers/dashboard.py`): a dependency-free JS SPA served at `/dashboard` with read-mostly JSON endpoints under `/api/dashboard/*`. nginx does not proxy `/dashboard` or `/api/dashboard`, so the console is reachable only on the host (localhost/SSH tunnel); the one exception is the SSE log stream at `/api/v1/logs/stream`, which is proxied for the dashboard's Stream view.
- **Rust Native Core** (`native_rust/` → `libshino_native.so` via `rust_accel.py`): ctypes wrapper with pure-Python fallback. Exposes `shino_score_file` (risk-priority scoring), `shino_estimate_tokens`, `shino_repair_yaml` (native YAML auto-repair), and `shino_extract_defs` (symbol/definition extraction).
- **9Router** (`model_routing.py` + `.secrets.toml` model chain): fail-fast fallback — primary `tokenrouter/deepseek/deepseek-v4.1-flash-1017-free` via the 9Router gateway, then OpenRouter `:free` models (nemotron-3-ultra-550b-a55b, ernie-5.5-flash-preview, nemotron-3.5-super-vl, nemotron-3.5-lightning, nemotron-3-nano-omni-30b-a3b-reasoning, gemma-4-31b-it, gemma-4-26b-a4b-it). `retry_same_model_on_timeout = false`; `model_routing.py` additionally routes small PRs to a cheaper primary model based on diff hunk/file limits. `model_weak` is unset in `.secrets.toml`, so weak passes (finding verifier, second-pass passes) resolve to the primary model and then the fallback chain.
- **Elite Review Upgrade** (`pr_agent/servers/review_upgrade.py`): `INSTRUCTIONS_VI/JA/EN` blocks — 4-tier triage, severity ladder, evidence labels, anti-false-positive invariants, engine-rendered YAML output contract — applied on every review entry path (webhook, `/retrigger`, CLI, Rust gateway) via `pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command`. Learned repo invariants are distilled from `repo_memory/<repo>/feedback.jsonl`, sanitized (untrusted label, instruction-override/role-spoof stripping) before injection.
- **Finding Verifier + Confidence Gating** (`pr_agent/algo/finding_verifier.py`, `pr_agent/tools/pr_reviewer.py`): a second cheap-model pass re-reads each key finding against the diff with a refute-first rubric, assigns per-finding confidence 0–1, drops REFUTED findings, and fails open on error (180s total deadline). Findings below `finding_confidence_threshold` (default 0.4) are demoted to `[Informational]` or dropped per `finding_confidence_action`.
- **Fuzzy Dedup** (`pr_agent/algo/fuzzy_dedup.py`, `inline_comment_dedup.py`): token-Jaccard ≥ 0.63, same file within ±40 lines, ≥ 4 shared tokens; `key_issue` vs `suggestion` fingerprint kinds never cross-suppress; every suppression is logged.
- **Diff Secret Redaction** (`pr_agent/algo/diff_redaction.py`): provider-key prefixes, quoted/unquoted secret assignments, Bearer tokens, credentialed connection strings, and PEM private-key blocks are replaced with `[REDACTED]` before diff text reaches the LLM; line-count preserving so hunk headers and line numbers stay valid. Applied at all prompt assembly points plus `pr_line_questions`.
- **Skip-unchanged + Circuit Breaker + Repo Memory** (`pr_agent/algo/review_fingerprint.py`, `circuit_state.py`, `repo_memory.py`): a content fingerprint of the PR's own diff (hunk headers and context excluded) skips auto-triggered reviews when nothing review-relevant changed — manual runs never skip. Per-model circuit breakers persist across processes via `$SHINO_CIRCUIT_STATE_FILE` (default `<repo_memory>/.circuit_state.json`); repo memory location resolves via `AI_REVIEW_REPO_MEMORY`.
- **Delta Review** (`pr_agent/algo/pr_processing.py`): on `synchronize` pushes, `delta_review_enabled` scopes `/review` to files changed since the last-reviewed head SHA (GitHub compare API), with a watermark persisted in `repo_memory/delta_state.json`. Fail-open: missing state, compare errors, or an empty scoped file set all fall back to a full review. Default off.
- **Per-Repo Instructions** (`repo_instructions_enabled`): fetches the first existing of `.shino-review.md`, `.github/shino-review.md`, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.github/copilot-instructions.md`, `copilot-instructions.md`, `context.md` (~8KB cap) from the PR base ref and injects it as an untrusted `REPO INSTRUCTIONS` section. Missing file or fetch failure is a no-op.
- **Directory Instructions** (`dir_instructions_enabled`, default on): for each directory touched by the diff (max 6 dirs, ~6KB total, 2K chars/file), the first existing of `.shino-review.md` / `AGENTS.md` / `CLAUDE.md` at that level is injected as an untrusted `DIRECTORY INSTRUCTIONS` section — nested per-directory rules like Greptile/Augment.
- **Quality Gate + A-E Ratings** (`quality_gate.py`, SonarQube-inspired): a deterministic pass/fail verdict over the verified findings — each configured condition is an error predicate (`{"metric","op","value"}`, metrics: `p0_count`–`p3_count`, `total_findings`, `security_count`, `bug_count`/`vulnerability_count`/`code_smell_count` issue types, `hotspot_count` unconfirmed-security findings, `score`) and the gate fails when ANY evaluates true. Enabled per-repo via `.shino-review.json` `qualityGate` (`enabled`, `conditions`, `ignoreSmallPrs.maxHunks` fudge factor) or globally via `pr_reviewer.quality_gate_enabled` (default off → zero behavior change); unset conditions fall back to a built-in preset (any P0 or score < 3.0). A failed gate fails the `ai-review/shino` commit status and blocks auto-approve; ratings map worst-severity-per-quality (security findings → security, bug/edge_case → reliability, rest → maintainability) to Sonar-style A–E letters, rendered in the review footer, structured snapshot, run records, and the dashboard artifact panel. Security findings the verifier could not confirm render as a collapsible "Security hotspots" section (file:line list for human review) plus a `· security hotspot` tag on their inline comments, and the footer shows the issue-type mix (`Issues: N bug/N vuln/N smell`).
- **Repo Review Config** (`.shino-review.json`, `pr_agent/algo/repo_review_config.py`): deterministic per-repo tuning fetched through the git provider (local checkout preferred, mtime-keyed) — `ignorePatterns`, `strictness`, `autoReview` triggers, `reviewDrafts`, `oncePerPr`, `prFilters`, `commentRouting`, display flags, `autoEffort`, `mergeRiskLabels`/`reviewEffortLabels`, `preMergeChecks`, `tools` toggles, `findingSections`, `maxFiles`/`maxHunks` overrides, plus Graphite-style `customRules` (natural-language team rules, max 10) and `exclusions` (situations to never comment on, max 10) rendered into the review prompt as untrusted guidance. Absent or unreadable file yields `{}` — zero behavior change, no LLM cost.
- **Comment Routing & Display**: the `commentRouting` block is the per-repo inline opt-in even when global `inline_key_issues=false`; `inlineMinSeverity` (P0–P3) floors which findings go inline, `maxInlineFindings`/`maxSummaryFindings` cap placements. `showResolvedFindings` renders a collapsed resolved-findings section on re-reviews; `showContextSources` adds a `<sub>Context: …</sub>` footer listing verifiably-used context feeds; the merge-readiness footer gains deterministic factor hints below score 4.0.
- **PR Filters** (`prFilters` in `.shino-review.json`, auto-review gate only): `labels`/`excludeLabels`, `authors`/`excludeAuthors`, `branches`/`excludeBranches`, plus `ignoreTitles` (case-insensitive regex), `allowOnlyFolders` (fnmatch over PR file names via bounded API call, fail-open), and `ignoreBotAuthors` (case-insensitive substring on login).
- **Thread Resolution** (`resolve_fixed_review_threads`): when a complete review run marks a previous finding RESOLVED, the GitHub review thread carrying our earlier inline comment is resolved — batched GraphQL mutations, marker + file/header/lines heuristic matching, capped at `resolve_fixed_review_threads_max` (20). Best-effort; failures never block the review.
- **Commit Status Check** (`review_status_check_enabled`, default off): after a run, posts an `ai-review/shino` commit status on the PR head SHA — success with a findings summary, failure on review error. Best-effort, GitHub only.
- **Context Enrichment** (`shino_context_enricher.py`): path-based rules discovery (`.shino/rules.yaml`, `.coderabbit.yaml`, `.greptile/rules.md`), linked issue context (`Closes #N` → acceptance criteria), developer feedback learning (false positive / intentional suppression), calibrated confidence score (1/5 – 5/5), and real diff summary. Runs on both the single-shot and chunked review paths.
- **Repo Knowledge + Existence Checks** (`pr_agent/algo/repo_knowledge.py`, `existence_check.py`, `verifier_repo_context.py`, `crossfile_context.py`): deterministic repo-context layer closing the diff-only blind spot — ref extraction resolves changed-file imports/classes/route registrations into a fenced `REPO KNOWLEDGE` prompt block (missing files/symbols, resolved refs, model excerpts, `CALLEE CONTEXT` depth-2, `API ROUTE CONTEXT` frontend→backend chains, `PROJECT CONTEXT` from intent docs); `existence_check` injects `[P1]` findings for high-confidence misses (missing files, imports, classes, SQL tables) pre-review and re-verifies published "undefined/missing" claims post-review; the finding verifier gets a bounded `REPO EVIDENCE` block so it can CONFIRM/REFUTE against real repo content. Repo view is cached as an index + reused shallow clones (`existence_check_index_cache_ttl_seconds`, default 6h). Per-repo scoping via `repo_context_repos`/`repo_context_exclude_repos`/`crossfile_context_repos`; all fail open.
- **Business-Logic Second Pass** (`pr_agent/algo/business_logic_review.py`, opt-in `business_logic_pass_enabled=false`): one extra model call re-reads the same diff plus the `repo_context` block hunting workflow-level defects the line-focused pass misses (UI/API contract mismatches, batch-vs-per-item semantics, state loss across pagination, error paths that strand the UI). Findings dedupe against existing ones and merge before verification; the diff is chunked on file boundaries (`business_logic_pass_max_chunks`, `business_logic_pass_max_chunk_tokens`) with per-call timeout. Default off — free-tier models could not complete large-diff calls in benchmarks.
- **Learnings Loop** (`pr_agent/algo/repo_learnings.py`, `learnings_enabled=true`): human replies to our published review comments are captured via the `pull_request_review_comment` webhook into `repo_memory/learnings/<owner>__<repo>.jsonl` and injected back into prompts as a bounded, explicitly-untrusted `TEAM FEEDBACK` section (`learnings_max_chars=1500`) so recurring rejected patterns temper future reviews. Capture and injection both fail open.
- **Coalescing Scheduler + Token-Budget Shedding** (`github_app.py::_dispatch_coalesced`, `pr_reviewer.py`): N retriggers on the same PR coalesce into ≤1 rerun of the newest request with a queued-ack comment; auto-command/retrigger failures post a notice instead of failing silently. When a prompt exceeds the token budget, `repo_context` inner sections shed in a fixed priority order — `GITNEXUS SYMBOL CONTEXT` / `API ROUTE CONTEXT` / `CALLEE CONTEXT` and model excerpts first, tiny deterministic existence checks (`MISSING FILES`/`MISSING SYMBOLS`) last — so a smaller-context review still runs instead of failing.
- **Chunked Reviews**: sequential chunk loop with an `<already_found_findings>` rolling summary (untrusted-labeled) so later chunks do not repeat earlier findings; `semantic_chunking` (default off) keeps import-linked files contiguous; Rust-native `shino_score_file` sorts files by risk.
- **Static Triage (opt-in, not yet wired)** (`pr_agent/algo/static_triage.py`): standalone linter triage module gated by `SHINO_STATIC_TRIAGE` (default off); 15 linter integrations (ruff, bandit, flake8, pylint, mypy, eslint, tsc, semgrep, phpcs, phpstan, shellcheck, rubocop, golangci-lint, clang-tidy, clang-format). Not yet integrated into the review pipeline.
- **CI Severity Gate** (`pr_agent/cli.py`): `SHINO_REVIEW_CI_GATE=off|findings|strict` maps review output to exit codes 0 (pass), 2 (actionable findings), 8 (hard fail / blocking severity). Default off.
- **Run Store + Failure Alerts** (`pr_agent/algo/review_run_store.py`): every completed or failed command run is appended to `repo_memory/review_runs.jsonl` (capped at 2000 lines, oldest half dropped on overflow) with a bounded per-finding payload for the dashboard detail view. Consecutive review-family failures are counted in `repo_memory/failure_alerts.json`; at 3 failures an aggregate "review keeps failing" PR notice is posted, throttled to once per 6 hours per repo+PR.
- **Log Rotation** (`pr_agent/log/__init__.py`): a daemon thread performs copytruncate-style rotation of `pr-agent.log` at 50MB keeping 3 backups (`pr-agent.log.1`..`.3`). Env overrides: `AI_REVIEW_LOG_MAX_BYTES`, `AI_REVIEW_LOG_BACKUPS`, `AI_REVIEW_LOG_ROTATION_INTERVAL`, `AI_REVIEW_LOG_PATH`.
- **3-Layer Skeptic Filter**: diff-line grounding / hallucination filter, overlap deduplication, chill/balanced/assertive profile noise filter, and developer suppression.
- **Herdr TUI Monitor** (`monitor.py`): live terminal dashboard showing service status, port health (3000/80/20128), active model, timeout, language, and recent review activity streamed from `pr-agent.log`.

## Core Features

- **Two-Axis Isolated Audit**: Axis 1 checks standards/clean code (12 Fowler Code Smells, 5-Question Test Gate); Axis 2 checks spec conformance (acceptance criteria, missing requirements, scope creep).
- **Elite Review Instructions Everywhere**: severity ladder ([BLOCKING]/[IMPORTANT]/[NIT]/[QUESTION]), 4-tier triage ([Actionable]/[Informational]/[Already-Addressed]/[False-Positive]), evidence labels ([measured]/[inferred]/[guess]), and an engine-rendered YAML output contract — injected for `vi`, `ja`, `en` on webhook, `/retrigger`, CLI, and the Rust gateway path.
- **Generate→Verify Loop**: a second cheap-model pass verifies each finding against the diff (refute-first), assigns calibrated confidence 0–1, and drops refuted findings before publishing; sub-threshold findings are demoted or dropped.
- **Verified Finding Fields**: optional `reasoning`, `reproduction` (trigger steps), `fix_prompt` (copy-ready coding-agent prompt), and `category` (bug/edge_case/security/performance/accidental/style/docs/other) on every finding — rendered inline (`<details>` fixer block, category tag), in the summary markdown, and persisted to run records for the dashboard.
- **Structured Assessment Fields** (`require_risk_assessment`, `require_failure_modes`, `require_merge_recommendation`): config-gated review-output fields — overall `risk_level` (low/medium/high), up to three concrete `failure_modes` with detection/coverage notes, and a merge recommendation — merged across chunks and rendered in the published review, run store, and dashboard.
- **Structured XML Violation Tags**: machine-parsable `<review_findings>` blocks for AI coding subagent remediation handoff.
- **Review Loop Governance**: max 3 rounds hard stop, scoped commit review from round 2 onwards, batch review thread resolution via GitHub GraphQL aliases.
- **Large PR Risk-Priority Chunking**: Rust-native `shino_score_file` sorts files by risk so high-risk files are reviewed first; chunked runs carry a rolling prior-findings summary.
- **Skip-unchanged Reviews**: auto-triggered runs skip the LLM pass when the PR's own diff fingerprint is unchanged; manual runs always review.
- **Delta Reviews**: synchronize pushes can re-review only files changed since the last-reviewed SHA (fail-open to full review).
- **Repo-Context Verification**: deterministic repo knowledge (missing files/symbols, resolved refs, callee depth-2, API route chains, project context), pre/post-review existence checks, and a `REPO EVIDENCE` block for the verifier — catches bugs invisible from the diff alone.
- **Business-Flow Pass + Learnings**: opt-in second pass for workflow-level defects (default off, chunked, fail-open); human review replies feed a bounded untrusted `TEAM FEEDBACK` block back into future prompts. 👍/👎 reactions on bot review comments are polled (GitHub sends no reaction webhook) into `kind="reaction"` learning records — negative votes become suppression signals for repeat findings.
- **Per-Repo Instructions**: repo-shipped instruction files (`.shino-review.md`, `AGENTS.md`, `CLAUDE.md`, …) steer reviews as untrusted context.
- **Auto Thread Hygiene**: threads carrying findings a later run marks RESOLVED are resolved automatically (bounded per run).
- **Addressed Detection**: on complete reviews, findings whose anchored lines were modified by commits since the last review are marked addressed in the persisted finding state (`review_finding_state.py`) — mechanically detected, distinct from the model's [Already-Addressed] triage — and stop re-posting on later pushes.
- **One-Click Fixes**: findings whose issue body contains a well-formed ` ```suggestion ` fence keep the fence so GitHub renders its native "Commit suggestion" UI (opt-in).
- **Prompt Secret Redaction**: credential-shaped content is `[REDACTED]` before any diff text reaches a model provider.
- **Interactive Re-trigger Button**: SVG retrigger badge (dark/light mode) linking to `/retrigger` webhook endpoint.
- **PR Comment Commands**: `/checks` posts a deduped-per-SHA CI check-run/commit-status failure summary for the PR head; `/labels` suggests labels deterministically from title/keywords/changed paths (zero LLM cost); `/pause` (`/ignore`) and `/resume` toggle auto-reviews per PR; `/rate` (`/rate-limit`, `/limits`, `/quota`) shows usage and circuit-breaker status; `/repo-config` (`/configuration`) shows the resolved `.shino-review.json`; `/resolve` resolves this app's open review threads; `/tests` posts focused unit-test suggestions for the PR diff; `/review full` (or `/full`) forces a full-diff review bypassing delta scoping, `/review deep|fast` picks an effort preset. State-changing commands are collaborator-gated and fail open; bot authors are ignored. `/ask <question>` answers PR questions grounded in the diff **and** deterministic repo knowledge (files, symbols, routes).
- **CI Severity Gate**: `SHINO_REVIEW_CI_GATE` turns `pr-agent review` into a CI check with exit codes 0/2/8.
- **Ops Dashboard**: run history, PR inbox grouped by repo+PR, review detail and artifact routes (`#/reviews/<repo>/<pr>`), analytics with KPI cards and SVG charts, eval jobs, benchmarks with trend charts and A/B run comparison, persisted per-repo wiki docs (`#/wiki`, `#/wiki/<repo>`), static codebase scan with severity/rule filters and finding detail, tabbed settings editor, ⌘K command palette, keyboard navigation, EN/VI i18n.
- **Tri-lingual Review**: `vi`, `ja`, `en` only.
- **GitHub App Auth**: RS256 token authentication via `private-key.pem`, webhook secret, app ID.

## Ops Dashboard

The dashboard is a vanilla-JS SPA served by FastAPI at `/dashboard` (`StaticFiles` mount) with JSON endpoints under `/api/dashboard/`. The frontend is split per feature under `web/feature/` — `core/` (router, i18n, shared chart kit), `overview/`, `reviews/`, `stats/`, `eval/`, `benchmark/`, `wiki/`, `scan/`, `settings/`, `stream/`, `palette/` — over a shared base (`web/index.html`, `web/app.css`); there is no build step.

| Endpoint | Purpose |
|---|---|
| `GET /api/dashboard/overview` | Service vitals: uptime, log size, model chain state, recent counts |
| `GET /api/dashboard/queue`, `GET /api/dashboard/events` (SSE) | Pending/in-flight review queue state; live queue-change stream |
| `GET /api/dashboard/circuits`, `GET /api/dashboard/models` | Per-model circuit-breaker status; model chain + gateway health |
| `GET /api/dashboard/paused`, `GET /api/dashboard/memory` | Pause/resume state; learned repo-memory summaries |
| `GET /api/dashboard/activity` | Parsed review events tail from `pr-agent.log` with per-command counts |
| `GET /api/dashboard/runs`, `GET /api/dashboard/pr`, `GET /api/dashboard/analytics` | Structured run history from `repo_memory/review_runs.jsonl`; per-PR detail; aggregate metrics (success rate, severities, durations + p50/p95 latency, token/cost per PR, acceptance trend, per-category findings, reaction votes) |
| `GET /api/dashboard/eval`, `POST /api/dashboard/eval/run`, `GET /api/dashboard/eval/jobs` | Eval status, on-demand run trigger, async job list |
| `GET /api/dashboard/benchmarks` | Benchmark run history with per-run token totals |
| `GET /api/dashboard/settings`, `GET /api/dashboard/settings/schema`, `POST /api/dashboard/settings` | Settings viewer/editor; writes persist to `repo_memory/dashboard_overrides.toml` |
| `GET/POST /api/dashboard/llm` | LLM connection settings (api_base/key) through the same overrides layer |
| `GET /api/dashboard/scan` | Static rule-engine scan of the local repo (15 rules: secrets, injection, unsafe calls, …); severity/rule aggregates, 5-minute cache, `?fresh=1` bypass |
| `GET /api/dashboard/wiki`, `POST /api/dashboard/wiki/generate` | Repo list with wiki status; persisted wiki docs under `repo_memory/wiki/<repo>.json`. `?repo=` returns the saved doc; generate builds an LLM doc (structural fallback) for the local repo — remote repos report `gitnexus_required` |
| `GET /api/v1/logs/stream` (SSE) | Live service log stream (Stream view) |

UI features: PR inbox grouped by repo+PR, review detail route `#/reviews/<repo>/<pr>` with findings display, review artifact panel (verdict, score, file-scoped staleness), run selector, and JSON export; analytics/stats views with KPI cards, delta-vs-previous-period, and SVG line/bar/area charts; eval and benchmark views with trend charts, A/B run comparison, and token/cost columns; Wiki view with repo search, per-repo cards, persisted-doc reader at `#/wiki/<repo>` (page TOC with search, "On this page" rail, markdown rendering, Sync); Codebase scan view with stat cards, severity/rule filters, paged findings table, and a detail panel; settings editor with schema-driven grouped tabs and toggle switches; ⌘K command palette, `?` shortcut sheet, `g`+letter / `1`–`9` section jumps, `/` filter focus, EN/VI i18n (~290 keys). Read responses are memoized on file `(size, mtime)` plus a TTL cache, so file-backed data is never staler than one stat call.

**Dashboard auth**: a shared credential store + cookie-session login (no Basic-auth popup). When `auth.htpasswd_path` (`.secrets.toml`) or `AI_REVIEW_HTPASSWD` (env) points at an Apache htpasswd file (e.g. the same `.cliproxy.htpasswd` nginx uses), login requires username+password verified via `crypt` (apr1/bcrypt); alternatively `AI_REVIEW_DASHBOARD_PASSWORD` / `dashboard.auth_password` enables password-only mode. `DashboardAuthMiddleware` gates `/dashboard` + `/api/dashboard/*` behind a signed HttpOnly session cookie (7 days) issued by `web/login.html`; nginx can `auth_request` the same session via `GET /auth/check` (2xx allow / 401 deny) and redirect to `/login?next=…` on denial — one credential store + one login page can then front multiple proxied services. Unset credentials = open dashboard (dev default). `/api/v1/*` webhooks and `/retrigger` are outside the gated prefixes and keep their own auth.

Write paths are limited to `POST /api/dashboard/settings` and `POST /api/dashboard/llm` — both accept a whitelist of non-secret keys, drop secret-shaped field names, and write `repo_memory/dashboard_overrides.toml`, a last-precedence Dynaconf layer merged by `pr_agent/config_loader.apply_dashboard_overrides` and re-applied live after each write (no restart needed) — plus `POST /api/dashboard/wiki/generate`, which persists generated docs under `repo_memory/wiki/`.

## Directory Structure

```
/opt/AI-Review/
├── pr_agent/
│   ├── algo/              # shino review engine: rust_accel, model_routing, shino_context_enricher, git_patch_processing,
│   │                      #   review_merge, finding_verifier, fuzzy_dedup, diff_redaction,
│   │                      #   review_fingerprint, circuit_state, repo_memory, review_run_store,
│   │                      #   static_triage, chunk_context, ...
│   ├── servers/           # webhook servers: github_app.py (FastAPI + /retrigger), dashboard.py (ops SPA + JSON API),
│   │                      #   ops_panel.py (legacy panel + SSE log stream), review_upgrade.py (elite
│   │                      #   instructions + learned invariants), gunicorn_config.py, ...
│   ├── agent/             # PRAgent orchestration + CLI review-upgrade hook
│   ├── git_providers/     # GitHub/GitLab/Bitbucket/Azure DevOps providers
│   └── ...
├── native_rust/           # Rust native core (Cargo.toml, src/lib.rs, target/release/libshino_native.so)
├── web/                   # ops dashboard SPA — index.html + app.css base +
│                          #   feature/<area>/{js,css} modules (core, overview, reviews,
│                          #   stats, eval, benchmark, wiki, scan, settings, stream, palette)
│                          #   served at /dashboard
├── rust_gateway/          # Rust webhook/retrigger gateway (spawns `pr-agent review` CLI)
├── skills/                # shino-review, architecture-standards, security-hardening skills
├── evals/                 # eval harness: runner.py, case_runner.py, judge.py, harness_eval.js,
│                          #   baseline.json, corpus/ (review_cases.json + review_cases_hard.json), specs/, cases/
├── repo_memory/           # per-repo learned invariants + feedback.jsonl + .circuit_state.json +
│                          #   review_runs.jsonl + failure_alerts.json + delta_state.json +
│                          #   dashboard_overrides.toml + auto_approve_state.json + eval_jobs/ +
│                          #   wiki/<repo>.json (persisted generated wiki docs) +
│                          #   learnings/<owner>__<repo>.jsonl (team-feedback capture)
├── monitor.py             # Herdr TUI health dashboard
├── docs/                  # architecture.ja.md, skills-and-operations.ja.md, upgrade-notes(.ja).md
├── .secrets.toml          # runtime config (model chain, fallbacks, timeouts, GitHub app keys)
├── requirements.txt       # Python dependencies
└── README.md              # this file
```

## Installation & Running

```bash
# Create and activate virtual environment
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Build the Rust native core
cd native_rust
cargo build --release
cd ..

# Configure runtime
# Edit .secrets.toml with model, fallback models, timeout, language, and GitHub App credentials.
# Never commit real API keys or private keys.

# Run the webhook server
export PORT=3000
python3 -m pr_agent.servers.github_app
```

Once running, open `http://localhost:3000/dashboard/` for the ops console (or tunnel/forward port 3000).

### systemd service

The service runs as `pr-agent.service` (enabled):

```ini
[Unit]
Description=Qodo PR-Agent Webhook Server
After=network.target

[Service]
Type=simple
ExecStart=/usr/sbin/chroot /opt/devbox /bin/bash -c "cd /opt/AI-Review && source venv/bin/activate && export PORT=3000 && exec python3 -m pr_agent.servers.github_app"
Restart=always
RestartSec=5
Environment=PORT=3000

[Install]
WantedBy=multi-user.target
```

Manage it with:

```bash
sudo systemctl start pr-agent
sudo systemctl status pr-agent
sudo journalctl -u pr-agent -f
```

### Health monitor

Run the Herdr TUI monitor for live health status:

```bash
python3 monitor.py
```

The dashboard shows service running state (PID, CPU, memory, uptime), port 3000 / nginx 80 / 9Router 20128 health, active model, fallback, AI timeout, language, and recent review activity from `pr-agent.log`.

### Re-trigger a review

Post a review comment with `@shino-review review` on a PR, or open the `/retrigger` webhook endpoint:

```text
/retrigger?repo=<owner>/<repo>&pr=<PR_NUMBER>
```

The retrigger button in the PR review summary (dark/light SVG badge) links to this endpoint.

PR comment commands (posted as issue comments, handled by `github_app.py`): `/review` (+ `full`/`deep`/`fast` variants), `/checks`, `/labels`, `/pause`/`/ignore`, `/resume`, `/rate`, `/repo-config`, `/resolve`, `/help`, plus the learning commands `/remember` and `/fp`. See `pr_agent/tools/pr_help_message.py` for the in-product help text.

## Configuration (`.secrets.toml`)

Sample structure (do not store real API keys or private keys here):

```toml
[config]
ai_timeout = 180
response_language = "vi"
model = "openai/tokenrouter/deepseek/deepseek-v4.1-flash-1017-free"
fallback_models = [
    "openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
    "openai/openrouter/baidu/ernie-5.5-flash-preview:free",
    "openai/openrouter/nvidia/nemotron-3.5-super-vl:free",
    "openai/openrouter/nvidia/nemotron-3.5-lightning:free",
    "openai/openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openai/openrouter/google/gemma-4-31b-it:free",
    "openai/openrouter/google/gemma-4-26b-a4b-it:free",
]
# model_weak intentionally unset: weak passes resolve to the primary model,
# then the fallback chain (see pr_agent/algo/utils.py::get_model).
custom_model_max_tokens = 28000
num_retries = 0
retry_same_model_on_timeout = false
max_skills_tokens = 10000
require_risk_assessment = true
require_failure_modes = true

[openai]
key = "<REDACTED>"
api_base = "http://127.0.0.1:20128/v1"

[github]
deployment_type = "app"
app_id = 5611054
webhook_secret = "<REDACTED>"
user_token = ""
private_key = """
-----BEGIN RSA PRIVATE KEY-----
<REDACTED>
-----END RSA PRIVATE KEY-----
"""

[pr_reviewer]
inline_key_issues = true
persistent_inline_comments = true
final_update_message = false
enable_large_pr_chunking = true
max_number_of_calls = 5
num_max_findings = 3
finding_verification_enabled = true
finding_verification_batch_size = 15
finding_verification_timeout_seconds = 120
finding_verification_total_timeout_seconds = 180
finding_confidence_threshold = 0.4
finding_confidence_action = "demote"
chunk_prior_findings_summary = true
semantic_chunking = false
enable_review_skip = true
# AtoZ feature flags (see the flags table below):
repo_instructions_enabled = true
resolve_fixed_review_threads = true
resolve_fixed_review_threads_max = 20
review_status_check_enabled = false
outdated_rate_footer_enabled = false
fix_commit_enabled = false

[github_app]
delta_review_enabled = false
auto_approve_enabled = false
auto_approve_max_severity = "P3"
auto_approve_repos = []

[skills]
enabled = true
paths = ["/opt/AI-Review/skills", "skills"]
max_skills_tokens = 8000
```

Replace `<REDACTED>` values with actual credentials at runtime only. Never commit real keys.

### Feature flags (new automation surface)

All flags live in `pr_agent/settings/configuration.toml` — `[pr_reviewer]` for the publish-side flags, `[github_app]` for the webhook-side automation — and every one fails open and defaults to the conservative setting shown.

| Flag | Default | What it does |
|---|---|---|
| `delta_review_enabled` | `false` | On `synchronize`, scope `/review` to files changed since the last-reviewed head SHA via the compare API; watermark in `repo_memory/delta_state.json`; any failure falls back to a full review. |
| `max_concurrent_reviews` | `3` | Global cap on concurrent LLM command executions across all PRs/repos (the per-PR coalescing only bounds one PR). Excess requests wait in an in-memory queue — never dropped — and log `QUEUE_WAIT`. `<= 0` = unlimited. |
| `repo_instructions_enabled` | `true` | Inject the repo's first matching context file (`.shino-review.md`, `.github/shino-review.md`, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `copilot-instructions.md` variants, `context.md`; ~8KB) from the PR base ref as untrusted `REPO INSTRUCTIONS` context. |
| `dir_instructions_enabled` | `true` | Inject per-directory `.shino-review.md` / `AGENTS.md` / `CLAUDE.md` for up to 6 touched directories (~6KB total) as untrusted `DIRECTORY INSTRUCTIONS` context. |
| `quality_gate_enabled` | `false` | Deterministic SonarQube-style quality gate over verified findings (see Quality Gate bullet). Per-repo `qualityGate` block in `.shino-review.json` overrides; failed gate fails the commit status and blocks auto-approve. `quality_gate_ignore_small_max_hunks` (default 0) skips evaluation for tiny diffs. |
| `resolve_fixed_review_threads` | `true` | Auto-resolve GitHub review threads carrying our inline comments for findings a later complete run marks RESOLVED. Batched GraphQL, best-effort. |
| `resolve_fixed_review_threads_max` | `20` | Cap on thread resolutions per run; `0` disables. |
| `review_status_check_enabled` | `false` | Post an `ai-review/shino` commit status on the PR head SHA after each run (success = findings summary, failure = review error). GitHub only, best-effort. |
| `outdated_rate_footer_enabled` | `false` | Append the resolved-finding fraction to the published review footer. The `OUTDATED_RATE` log line is emitted either way. |
| `fix_commit_enabled` | `false` | Keep well-formed ` ```suggestion ` fences in inline comments so GitHub renders its native "Commit suggestion" button. GitHub only; never fabricates fixes. |
| `auto_approve_enabled` | `false` | After a successful publish, approve the PR only when every gate holds: no P0/P1 findings, every remaining finding verifier-CONFIRMED at or below `auto_approve_max_severity` (default `P3`), not a draft, repo in `auto_approve_repos` allowlist (empty = all), and the rate limit (1 approval/repo/hour, persisted in `repo_memory/auto_approve_state.json`). Skipped/incremental/failed reviews never approve. |
| Dashboard settings | — | `POST /api/dashboard/settings` writes whitelisted non-secret keys to `repo_memory/dashboard_overrides.toml`, a last-precedence Dynaconf layer applied live without restart. |

Related opt-outs already in tree: `persistent_finding_state`, `learnings_enabled` (team-feedback capture/injection), `resolve_outdated_inline_threads`, `auto_resolve_fixed_inline_threads`, `publish_error_details`.

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `SHINO_REVIEW_CI_GATE` | `off` (then `[config].ci_gate`) | `off`/`findings`/`strict` — map `review`/`review_pr` output to exit codes 0/2/8. `SHINO_REVIEW_SCORE_FLOOR` (default 50) sets the hard-fail score floor. |
| `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` | OpenRouter `provider.data_collection` policy sent with requests; `allow` opts in to provider training use. |
| `SHINO_LLM_NUM_RETRIES` | falls back to `[config].num_retries`, then `1` | Per-call client retries; caps LiteLLM client retries so they do not multiply the handler retry loop. |
| `SHINO_STATIC_TRIAGE` | `off` | Opt-in linter triage (`pr_agent/algo/static_triage.py`); not yet integrated into the review pipeline. Companion knobs: `SHINO_STATIC_TRIAGE_TOOLS`, `_TIMEOUT`, `_BUDGET`, `_MAX_FILES`, `_MAX_FINDINGS`, `_PROMPT_CHARS`, `_LINE_TOLERANCE`, `_OVERLAP`. |
| `AI_REVIEW_REPO_MEMORY` | repo-relative `repo_memory/` | Root directory for per-repo `feedback.jsonl` learned invariants, `.circuit_state.json`, `review_runs.jsonl`, `failure_alerts.json`, `delta_state.json`, `dashboard_overrides.toml`, `auto_approve_state.json`. |
| `SHINO_CIRCUIT_STATE_FILE` | `<repo_memory>/.circuit_state.json` | Persistent per-model circuit-breaker state file. `SHINO_CIRCUIT_PERSIST=0` disables persistence. |
| `AI_REVIEW_LOG_PATH` | candidate list | Explicit path for the service log (dashboard tail + rotation guard + SSE stream). |
| `AI_REVIEW_LOG_MAX_BYTES` | `52428800` (50MB) | Log rotation size threshold. |
| `AI_REVIEW_LOG_BACKUPS` | `3` | Rotated copies kept (`pr-agent.log.1`..`.N`). |
| `AI_REVIEW_LOG_ROTATION_INTERVAL` | `60` (seconds) | How often the rotation guard checks file size. |

## Evaluation (`evals/`)

- `evals/runner.py` — daily eval: runs each corpus case through the real pipeline (`pr_agent/cli.py --diff-file ... review`, plain-diff provider) and writes `evals/history/eval-*.json`. `--check-baseline` compares the run's metrics against `evals/baseline.json` (per-metric tolerances, min/max direction) and exits 1 on regression; `--update-baseline` rewrites the `metrics` section after an intentional upgrade.
- `evals/baseline.json` — committed baseline metrics + tolerances; the nightly `eval.yml` workflow runs `runner.py --dry-run --check-baseline` on the self-hosted `ai-review` runner (cron `17 2 * * *`), so a regressed pipeline fails the scheduled workflow.
- `evals/corpus/` — `review_cases.json` (default corpus) and `review_cases_hard.json` (24 harder cases, selectable via `--corpus`); `gen_hard_cases.py` regenerates the hard corpus from real fix diffs.
- `evals/case_runner.py` — single-case bridge used by the Node engine.
- `evals/judge.py` — LLM judge with an evidence cap: a PASS citing no concrete diff evidence (file path, identifier, call) is capped.
- `evals/harness_eval.js` — judged driver for `evals/specs/ai-review-pipeline.json`; injects a judgeFn that calls the local gateway, writes `evals/runs/<ts>/summary.json`.
- `evals/specs/` — structural invariant suites pinning the upgrade modules (model chain, review hook, verifier, fuzzy dedup, diff redaction, wiring); executed by the external eval engine (`/opt/devbox/root/.claude/evals/runner.js`, referenced by `harness_eval.js`). `evals/cases/` holds the diffs and ground truth.
- Dashboard `eval` endpoints surface runner status/jobs; `POST /api/dashboard/eval/run` triggers a run and `GET /api/dashboard/eval/jobs` polls async job state (records under `repo_memory/eval_jobs/`).
