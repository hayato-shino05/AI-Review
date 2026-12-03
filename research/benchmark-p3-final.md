# P3 Final Benchmark — shino-review vs Cubic (2026-12-03)

Method: latest-run findings per PR (review-state dedup), Cubic inline comments
from same PRs. Test repos: library-management (real feature branches), News-X.
All reviews ran the full P3 stack: repo_knowledge (REPO KNOWLEDGE + CALLEE
CONTEXT + API ROUTE CONTEXT) + existence_check (P3.2 + P3.6) + verifier.

## PR#270 — HoldController.php (seeded repo-context bugs)

| Bug class | Cubic | shino-review |
|---|---|---|
| Missing Reservation.php | P0 | ✅ [P1] Missing file/symbol + LLM finding |
| Wrong column available_copies | P0 | ✅ [P1] Model column/property mismatch |
| Book::find array-vs-object | P0 (same comment) | ✅ [P1] Array/object confusion |
| Missing route registration | P1 | ✅ [P2] Missing route registration |
| SQL injection $_GET | P0 | ✅ SQL Injection |
| IDOR cancel() | P0/P2 | ✅ Missing Authorization |
| Race condition | — | ✅ Race Condition |
| requireAuth 302-redirect on API | P2 | — |
| cancel() double-increment | P2 | — |

**Verdict: parity+/win** — all 4 deterministic classes caught; Cubic adds 2
semantic P2s (redirect semantics, double-cancel invariant) we missed.

## PR#271 — bulk borrows (frontend + e2e, real branch)

- Cubic (4): missing return_date field, per-item condition, pagination loses
  selections, test gap — all functional UX/business-flow bugs.
- Ours (5): type assertion, missing input validation, shared bulkError state,
  duplicated constants, invalid mock shape — code-quality issues.
- **Overlap: ~0. Cubic wins** — its findings require understanding intended
  workflow semantics; ours are static/local.

## PR#272 — admin holds (frontend, real branch)

- Cubic (4): **P1 fulfillHold creates loan under staff `$user->id`** (needs
  HoldService callee), stale-response race, test stub gaps ×2.
- Ours (6): inconsistent API prefix, loading state bug, API path mismatch,
  redundant validation, race condition, missing dependency.
- Partial overlap on API-prefix/stub theme. **Cubic wins** — the P1 requires
  service-layer semantics; API ROUTE CONTEXT did not resolve this repo's
  custom Router:: routes on the live run (ARC absent from all prompts —
  caveat, needs investigation).

## PR#273 — extension approval (Laravel backend + frontend)

- Cubic (2): **P1 returned loans still show approve buttons** (frontend
  condition only checks pending extension), P2 stub missing data.extension.
- Ours (6): missing backend endpoints, hardcoded test ID, error handling,
  missing deps, race on extension status, [P1] column mismatch (Extension.id).
- Overlap: test-stub/envelope theme partially shared. **Split** — we add a
  deterministic model finding Cubic lacks; Cubic's P1 frontend-state bug missed.

## News-X#1/#2 — seeded PHP bugs (no Cubic baseline)

- #1 (6): race, SQLi, state-via-GET, ignored query failures, missing auth,
  hardcoded creds — covers all seeded classes.
- #2 (6): 2× [P1] missing file (db.php, auth.php — distinct targets, not dupes),
  silent error handling, SQLi, no input validation, missing deps.

## FP assessment

- Deterministic findings (missing file/column/route/shape): verified TP on
  PR#270 fixture — 0 FP observed.
- LLM findings: plausible, mostly actionable; "Missing Backend Endpoints" on
  #273 needs verification (may be FP if routes exist outside scanned files).
- No evidence of FP regression vs pre-P3 runs.

## Scorecard

| Dimension | shino-review | Cubic |
|---|---|---|
| Deterministic repo-context (files/symbols/columns/routes/shape) | ✅ strong (P3.2+P3.6) | ✅ strong (graph/wiki) |
| Repo-context semantic bugs (service behavior, frontend state) | ❌ weak | ✅ strong (pull-context) |
| Functional/business-flow UX bugs | ❌ weak | ✅ strong |
| Test-quality findings | ✅ parity | ✅ parity |
| Diff-local bugs (SQLi, race, auth) | ✅ parity | ✅ parity |
| False positives | low observed | low (filtering stage) |

## Remaining gap → next candidates

1. **API ROUTE CONTEXT not firing live** — implemented+tested but absent from
   all live prompts; debug route-file discovery on custom `Router::` repos.
2. Semantic service/frontend-state bugs need agentic pull-context or
   role-split micro-agents (P3.10) — the last structural gap.
