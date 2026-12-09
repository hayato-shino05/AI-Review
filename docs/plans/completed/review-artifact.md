# Execution Plan: Review artifact (report card) in PR detail

Date: 2026-12-08

## Status

Active

## Outcome

PR detail (`#/reviews/<repo>/<pr>`) gains a "Review artifact" panel above Findings: verdict + merge-readiness score, findings grouped by file with diff-anchored evidence quotes, confidence, and an explicit "not verifiable from diff" section. Spec: `PRODUCT.md` §10 "Review artifact decisions"; prototype: `prototype-review-artifact.html`.

## Context

- Backend already stores everything needed: run records carry `score` (0–5 deterministic), `head_sha`, `model`, `duration_s`; `findings[]` carry severity/file/line/title/content/reasoning/confidence/suggestion. `/api/dashboard/pr` returns `meta`, `files` (with unified `patch`), `findings`, `score`.
- `web/app.js` already has `parsePatchRows`/`diffLineHtml` for diff rendering — evidence reuses them.
- Decisions (user-approved): deterministic score (already implemented server-side as 0–5), muted green/red diff colors inside evidence only, file-scoped staleness, latest-run artifact.

## Scope

In scope:

- `renderPrArtifact()` panel in `web/app.js`, inserted between `#rvd-head` and Findings.
- Verdict mapping from score 0–5 + P0 presence.
- Evidence extraction: locate finding file+line inside `prd.files[].patch`, render ±context window.
- "Not anchored to diff" findings listed under a not-verifiable section.
- `stale` block on `/api/dashboard/pr`: compare run `head_sha`→PR head, classify overlap with finding files.
- i18n EN+VI keys; parity test must pass.

Out of scope:

- Backend schema changes (none needed — run records already carry score/head_sha/findings).
- Severity filter chips, artifact JSON view, `/artifact` route, incremental re-score (cubic-style), line-level staleness refinement (`get_changed_lines_since` exists for a later pass).

## Approach

1. Add `art.*` i18n keys (EN+VI).
2. `artifactEvidence(f, files)` — find file entry, parse patch, window ±4 rows around finding line; return rows or null.
3. `renderPrArtifact(prd, sorted, repo, pr)` — build panel HTML; call from `loadReviewDetail`.
4. Panel states: no runs yet → hidden; latest run failed → failed note + retrigger hint; clean (0 findings) → approve card; normal → verdict + grouped findings.
5. Verify: i18n parity test, dashboard tests, manual Playwright check on local mount.

## Risks And Recovery

- Patch line numbers vs finding `line`: findings reference new-file line numbers; patches parsed with new-side numbering — mismatch possible on deleted/context lines; fall back to "not anchored".
- `meta.head_sha` field name assumed from existing usage (`renderPrFindings`); verify at runtime.
- Rollback: single-function addition + one panel div; revert commit.

## Progress

- [x] Research: backend fields confirmed sufficient
- [x] i18n keys (EN+VI, parity test green)
- [x] artifact render + evidence extraction (`renderPrArtifact`, `artifactEvidence`, `_openArtFiles` survives 20s poll)
- [x] file-scoped staleness: `_stale_scope` + `stale` field in `/api/dashboard/pr`; 4 new dashboard tests
- [x] tests + manual verify: 65 pytest green; Playwright 3 scenarios (fresh / stale-findings / moved-clean) green
- [x] commit `de2a314` (web/app.js, web/app.css, dashboard.py, dashboard_test.py)
