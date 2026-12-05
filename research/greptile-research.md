# Greptile Deep Research — feature inventory & upgrade map for AI-Review

Date: 2026-12-05 · Sources: docs.greptile.com, greptile.com/blog+changelog, G2/Capterra/Trustpilot reviews, HN/Reddit threads, Martian/AIMultiple/Signal65 benchmarks, DEV Community/Codetoolpilot comparisons. See agent transcripts for full citations.

## 1. Greptile feature inventory (sourced)

### Core review
- Inline comments w/ severity P0-P2 + per-finding confidence; PR-level 0-5 merge-readiness score in summary comment
- Plain-language PR summary + auto-generated diagrams (sequence/flow)
- Suggested fixes on every comment; "Fix with your Agent" (Claude Code/Cursor/Codex/Devin) + "Fix All" buttons; comments resolve when fix pushed
- Review tiers: Base(1cr)/Plus(3cr)/Apex(10cr)/Auto — depth scales with PR risk/size
- Auto-approve PRs scoring 5/5, with risk ceiling + label/branch/author/file filters; excluded categories: auth, secrets, billing, migrations, infra, CI, public APIs
- Commit status check via Checks API (default on)
- Status emoji on PR: analyzing(~3min)/done/failed
- Triggers: autoReview=[open,push,rebase], draft toggle, PR filters (labels/authors/branches/keywords), `@greptileai` manual command
- Config: `.greptile/config.json` + `rules.md` + `files.json`, directory-scoped cascading; `strictness` 1-3, `commentTypes` [logic,syntax,style], `ignorePatterns`, `statusCheck`
- Learning: 👍/👎 reactions + explanatory replies + commit-analysis (which comments got addressed); ~2-3 weeks to adapt; suppresses ignored comment types after 3+ ignores unless critical

### Codebase context
- Graph index: AST parse → docstring per node → embeddings + topology; review traverses graph outward from changed files (callers, importers, tests)
- Agentic search: agent reviews search-result relevance, follows references
- v5 swarm: parallel agents each explore ONE bug hypothesis; median review 5:04→2:25s, addressed-comments 52%→66%
- Multi-model router: per-task model selection
- Repo clusters / `context.repos`: up to 7 related repos read as context (SDKs, shared types)
- Knowledge Base: auto-generated living docs (index, per-area docs, reverts section); +12.2% bugs caught; team-editable
- TREX: sandbox execution — dev servers, mocks, browser agents, videos/logs as evidence; +20% bugs; 3 credits/run

### Dashboard/analytics
- PR Reviews + Bugs Caught tabs; filters team/repo/author/time; export
- Metrics: PRs reviewed, total reviews, avg reviews/PR, median comments/PR, avg merge time, bugs caught stacked by severity; leaderboards (top repos, most-commented PRs)
- Security review analytics: open findings by severity, affected PRs, 14-day trend
- MCP reports: PR status, weekly summary, team metrics (completion rate, stale PRs, issues-by-file)
- Agent leaderboard: revert rate, churn, P0s generated per AI agent
- New PR inbox: merge checks + code tour + chat with PR + bulk approve/merge

### Integrations
- GitHub/GitLab/Bitbucket/Gitea/Perforce/Azure-less; Jira + Linear issue context; MCP server (Claude/Cursor/VS Code/Codex); CLI (committed changes only); Slack via Zapery; REST API /v2 query+search+repos

### Community sentiment (sourced)
- PRAISED: codebase-graph context (cross-file bugs), benchmark leadership (Martian F1 65.1% #1, 84.3% precision; own bench 82% catch), TREX runtime evidence, learning system, self-host/air-gap
- COMPLAINED: unpredictable usage billing (75+ reports, 5-10x surprise bills), slow support, FP noise on large PRs (8-10 comments/PR, only 2-3 actionable; ~25% FP ratio AIMultiple), CLI can't review uncommitted changes, no Azure DevOps, latency degradation windows

## 2. Gap map vs AI-Review (this repo, main @ 9d1ec56)

### Already equivalent or better
| Greptile | AI-Review |
|---|---|
| Inline severity comments | P0-P3 + inline comments + state markers |
| Per-finding confidence | confidence 0-1 stored per finding (new) |
| Suggested fixes | `fix_commit_enabled` suggestion fences |
| Auto-approve | `auto_approve_enabled` (conservative gates) |
| Status check | `review_status_check_enabled` (Checks API) |
| Repo rules file | `.shino-review.md`/`AGENTS.md`/`CLAUDE.md` → repo_context |
| Issue context | `ac_traceability_enabled` (linked issue AC items) |
| Learning | `repo_learnings.py` + finding state RESOLVED/DISMISSED + resolveReviewThread |
| Analytics | Stats view: per_repo/model/command/outcome/errors/findings_by_file/trend |
| PR detail UI | meta + findings + diff browser (new) |
| Deterministic pre-checks | `static_triage.py` + `existence_check.py` |

### Feasible upgrades (no paid model needed)
1. **PR-level merge-readiness score** — deterministic 0-5 from findings severity/count/verifier state; publish in summary comment + show in dashboard header. Cheap, high signal (Greptile's headline feature).
2. **Repo review config file** — extend `.shino-review.md` support with a JSON/TOML sibling (`.shino-review.json`): `ignorePatterns`, `strictness` (1-3 → maps to confidence threshold + num_max_findings), `commentTypes` filters, `autoReview` triggers, PR filters (labels/authors/branches), `statusCheck` toggle. All deterministic gating — no LLM cost.
3. **Searchable findings table** — Stats view: per-finding rows across all runs (repo/PR/sev/file/title/date/model) from run store; export CSV. Data already stored.
4. **Per-author + per-model leaderboard** — add `author` to run record (cheap, from webhook payload); Stats: reviews/PRs/findings per author, per model; "agent leaderboard" analogue.
5. **Static triage surfaced in UI** — deterministic findings (static_triage/existence_check) shown as a separate "Static analysis" section in PR detail + counts in run record.
6. **Trigger/draft config** — skip drafts option, review-on-push vs open-only, label filters (part of #2).
7. **Reaction-based learning loop** — capture 👍/👎 on our review comments (webhook `reaction` events or comment replies) → feed `repo_learnings`/finding-state dismissals. Closes Greptile's signature learning loop; medium effort.
8. **"Copy fix prompt" button** — dashboard finding detail → copy file:line + content + suggestion as a ready prompt for a coding agent (Greptile's "Fix with your Agent" equivalent, zero infra).
9. **Review effort presets** — `/review`, `/review deep` mapping to config presets (chunk size, num_max_findings, verifier on/off, dimensions) — cheap tier analogue.

### Not feasible on current infra (documented, do not attempt)
- **TREX runtime sandbox** — no execution environment; free-tier can't run services/browsers. Would need dedicated sandbox infra + paid models.
- **Full codebase graph index** — Greptile's AST+embeddings graph is a platform-scale build; our repo index cache + callee-2 + crossfile_context is the pragmatic subset. Could grow toward it later (incremental).
- **Swarm parallel agents** — N parallel LLM calls per PR = cost/latency blowout on free tier; chunked sequential review is the viable analogue.
- **Knowledge-base auto-docs** — possible as offline batch job later (one LLM call per repo section), low priority vs review quality.
- **MCP server for IDE** — possible later (expose /api/dashboard data); medium effort, niche value for single-user deployment.
- **Jira/Linear live integration** — AC traceability covers the core need; full bi-directional sync is integration-heavy.

## 3. Recommended next batch (P0-feasible)
Order by value/effort: #1 score → #2 repo config → #3 findings table → #5 triage UI → #4 author stats → #8 copy-fix → #7 reactions → #9 presets → #6 triggers.
