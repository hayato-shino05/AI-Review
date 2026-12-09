# PRODUCT.md — Shino Review Ops Dashboard

UX specification for the ops console of an AI PR-review bot. Source of truth for MODE B prototyping.

## 1. Purpose

Single-user, self-hosted ops console answering, in priority order:

1. "Is the reviewer healthy right now?" (<2s)
2. "What did it find on this PR, and why?" (<5s)
3. "Why did this review fail / is the model degrading?" (<10s)
4. "How accurate is it (evals), and is it getting better?" (periodic)
5. "Configure LLM/review behavior without editing TOML." (occasional)

## 2. Existing Context

- Stack: FastAPI backend (`pr_agent/servers/dashboard.py`), vanilla-JS SPA (`web/`), zero build step, monochrome Cursor-style design system (black `#000` / surface `#111` / white sole accent / Inter + Geist Mono).
- 7 hash routes: `#/overview` `#/reviews` `#/stats` `#/eval` `#/benchmark` `#/logs` `#/settings`, plus PR-detail `#/reviews/<repo>/<pr>` and ⌘K palette.
- Live data: SSE `/api/dashboard/events` (queue changes), SSE log stream, 10s polling with `.stale` dimming.
- Domain concepts exposed: findings (P0–P3), verifier verdicts, breakers/fallback chain, delta reviews, repo memory, eval recall/judge scores.
- Constraints: localhost/single-user, no auth, EN+VI i18n required, reduced-motion respect, no gradients, flat aesthetic, no multi-tenant chrome.

## 3. Target UX

Evidence-first, status-first, jargon-free. The dashboard should feel like an instrument panel for a trusted-but-imperfect agent: show what it did, show its receipts (evidence, confidence, run metadata), and make failure legible. Not a SaaS marketing surface — a workbench.

## 4. User Journey

- **Entry**: land on Overview → status line answers health in one glance.
- **Daily**: Reviews inbox → PR detail → findings with evidence; Stream for live debugging.
- **Interruptions**: breaker open → Overview degraded state with cooldown; LLM down → connection indicator; stale panels dim with "updated Xs ago".
- **Tuning**: Settings schema-driven groups with human labels (raw key shown as mono secondary); LLM card for api_base/key.
- **Trust loop**: Eval + Benchmark for regression confidence; run ledger for audit.

## 5. Flow Specification

Primary flow: Overview → Reviews → PR detail → finding expand (evidence/suggestion/confidence) → copy fix prompt / open on GitHub / retrigger. Secondary: ⌘K → any route or action. Recovery: stale panel → auto-recovers on next successful poll; breaker → auto-retries; LLM settings → save → live.

## 6. Screen & State Inventory

| Screen | States |
|---|---|
| Overview | healthy / degraded (breaker, errors) / empty (no reviews in flight) / stale |
| Reviews | grouped inbox / filtered / empty / paused badge / live SSE update |
| PR detail | findings expand / diff expand / run history error / no findings |
| Stats | charts / filtered / empty |
| Eval | run ledger / running (job id) / results / empty |
| Benchmark | latest vs previous delta / empty |
| Logs | streaming / paused / autoscroll off / filter |
| Settings | schema groups / inline edit / LLM card / save toast |
| Palette | open / filtered / action confirm |

## 7. Interaction Requirements

- Every destructive action (clear key, retrigger-all) needs confirmation. `[gap]`
- All async actions show pending → success/error toast; no silent failures.
- Keyboard: existing ⌘K, `?`, `/`, `1-7`, `G+letter`, `J/K`, `R`, `Esc` preserved.
- Severity = text + weight (grey ramp P0→P3), never pill badges.
- i18n: every new string needs EN+VI; VI falls back to EN label where translation absent.

## 8. UX Patterns & Research Findings

**ADOPT** (evidence: competitor research):
- Findings grouped by file with unresolved counts; severity as text not pills (CodeRabbit).
- Status tabs carrying counts; color reserved for action-needed (GitHub checks pattern).
- Config as file-first (JSON/TOML) with UI preview/edit overlay (CodeRabbit `.coderabbit.yaml` pattern — already matches our overrides.toml design).
- Cost/token summary cards with filters (Kodus).
- Evidence-anchored findings: code quotes + confidence + explicit "not verifiable from diff" section (Ren Labs/Cerber; aligns with trust-gap research).
- Deterministic risk score 0–100 mapped from severity for triage (Farol/MicroReview).

**ADAPT**:
- Greptile confidence 0–5 → binary ready/not-ready for single-user.
- Sentry issue-stream rows (age, first-seen, unread dot) for runs list.
- Linear inbox → split "needs action" vs "history".
- Slash-command palette intent modes for ⌘K extension.

**INSPIRATION**: thinking/progressive-disclosure blocks (Sentry Seer), live token/cost tracking (Ellipsis), cubic intent-ordered diffs.

**REJECT**: multi-tenant SaaS chrome, radar/analytics dashboards, Slack digests, multi-agent debate loops, auto-merge, sequence-diagram generation (cost/ROI poor for vanilla-JS single-user).

## 9. Reference Board

CodeRabbit findings UI, GitHub checks/PR threads, Linear inbox, Sentry issue stream + Seer thinking blocks, Vercel deploy logs, Kodus cost cards, Farol review artifact schema.

## 10. Product Decisions

- Monochrome single-accent stays — it is the differentiator; "breakthrough" comes from information design, not color.
- Review artifact direction (JSON schema with verdict/score/chapter walkthrough) chosen over pure-table UI: gives eval-friendly, shareable output.
- Evidence anchoring prioritized: highest trust ROI per research.
- Two-pass model tiering (bulk → critical re-review) deferred — backend change, needs eval gate first.
- No onboarding wizard: empty states with action hints suffice for single-user tool. `[decision]`

### Review artifact decisions (2026-12-08, user-approved)

- **Diff colors**: muted green/red allowed *inside evidence blocks only* (GitHub-diff convention); all chrome stays monochrome.
- **Score semantics**: deterministic, computed server-side from findings — `score = 100 − Σ(penalty × confidence)` with P0=25, P1=12, P2=5, P3=2; unverified findings count at half weight. Not model-emitted (eval-friendly, explainable). Verdict thresholds: ≥85 Approve · ≥60 Approve with comments · ≥30 Changes suggested · <30 or unresolved P0 → Request changes. Partial artifacts (verifier failed) get no score.
- **Head-moved staleness (file-scoped)**: artifact stores `head_sha` + files-with-findings + reviewed file set. On new head, diff `old..new`: changed files ∩ artifact files = ∅ → soft note "head moved, findings unaffected"; overlap → "outdated" state (verdict dimmed, findings viewable, retrigger prompted). Precedent: Greptile dismisses approval on any push; cubic re-reviews incrementally — we adopt cubic's incremental spirit but file-scoped for cost.
- **Which run**: artifact of the *most recent* run; partial/failed runs render their own states. Run selector deferred.

## 11. Assumptions & Open Questions

- Assume user is the repo owner/operator, not external reviewers — no RBAC needed.
- Open: does VPS deployment change anything (subpath `/ai-review/`)? Palette/routes are hash-based → unaffected.
- Open: risk-score display — surface on Overview card or per-PR badge?
- Open: review artifact — render in PR detail view, separate route, or both?

## 12. Non-goals

- Multi-user/teams, SSO, public sharing links.
- Auto-merge, autofix PRs, CI repair loops (explicitly rejected; safety + scope).
- Real-time collaborative features, mobile app.
- New color system, gradients, decorative animation.
- Sequence diagrams, architecture graphs in reviews.
