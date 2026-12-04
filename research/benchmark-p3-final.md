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

---

## Round 2 — after P3.12/13/14/15/16 + ROUTE_MAX_READS fix (2026-12-03 ~06:10)

New stack live: reasoning+confidence schema, PROJECT CONTEXT, API ROUTE
CONTEXT (all matched routes — read-budget bug fixed in 11beeca), callee
depth-2, verifier repo-evidence.

| PR | Cubic | shino round-2 | Overlap |
|---|---|---|---|
| #270 | 10 | 9 | 4/4 deterministic classes + SQLi/auth/IDOR/race; LLM now cites repo evidence verbatim ("resolved to app/Models/Book.php") |
| #271 | 4 | 3 | Partial — our watch-filter race on selectedIds is adjacent to Cubic's pagination-loses-selections |
| #272 | 4 | 3 | ARC now resolves all 3 frontend calls incl. fulfill→HoldService::fulfillHold chain; NOTE: service code uses `$hold->user_id` as loan owner — Cubic's P1 may be stale/FP on current head |
| #273 | 2 | 7 | **Cubic's P1 class CAUGHT**: "approve/reject buttons render on pendingExtension existence without checking actor/state" ≈ returned-loans-show-buttons; + deterministic Extension.id P1 |
| NX#1 | 0 | ~5 | P0 SQLi + seeded classes |
| NX#2 | 0 | 8 | missing-file P1s + SQLi + error handling |

### Key wins this round
- ARC fires live: `/holds/${id}/fulfill` → `HoldController::fulfill` →
  `HoldService::fulfillHold` full excerpt incl. owner-vs-operator comment
- #273 P1 ≈ Cubic's P1 — first semantic frontend-state catch
- Reasoning field live (`**Why:**` in comments), confidence gating active
- Caveat: #271/#273 round-2 retriggers failed on free-model quota; their
  scores are the 05:44/05:45 runs (new stack, pre-readfix — minor for #273
  PHP, relevant for #271 frontend)

## Round 3 — P4 stack + coalescing scheduler (2026-12-04 ~01:00 UTC)

Full stack live: P3 repo-context + P4.1 business-logic pass (opt-in, enabled
for benchmark) + P4.2 learnings + P5 coalescing scheduler + token-budget
shedding (`9cf6351`). All 6 PRs re-reviewed after free-model quota recovery.

| PR | Cubic | shino round-3 | Notes |
|---|---|---|---|
| #270 | 10 | 6 inline | SQLi P1, race P1, broken-authz P2, missing import P2, input-validation P2, missing Reservation model P2 |
| #271 | 4 | 6 inline | race-in-result-display P1, missing user_id validation P2, tautology test, large-class, hardcoded constants, ApiError shape — **Cubic's functional-UX bugs (return_date field, per-item condition, pagination) still missed** |
| #272 | 4 | 2 inline | fulfillingId dead-loading-state P2 + dead code P2; fulfillHold backend-semantic P1 still not flagged (service handles owner correctly — Cubic P1 likely stale) |
| #273 | 2 | 3 inline | missing authz check, unordered extension selection, missing unit tests |
| NX#1 | 0 | 10 inline | |
| NX#2 | 0 | 8 inline | |

### Infra findings this round
- **Token-budget bug (fixed `9cf6351`)**: 25k-token diff + injected repo
  context exceeded the 32k `max_model_tokens` clamp → every fallback model
  failed with "packed review diff does not fit the token limit". Fix: shed
  repo_context sections progressively (gitnexus → API route → callee →
  excerpts → project context → deterministic checks last) and refit.
  Fired 5× on #271 — review completed instead of dying.
- **Coalescing scheduler live**: retriggers during active reviews now fold
  into one pending rerun ("Retrigger coalesced into pending rerun" in logs)
  instead of N queued duplicate reviews.
- **Business-logic pass times out** on free models (TimeoutError → fail-open)
  — second LLM pass is too slow for the free tier; #271/#273 results above
  are main-pass only. Re-benchmark with paid/faster models before deciding
  `business_logic_pass_enabled` default.

## Round 4 — business-pass viability test (2026-12-04 ~09:30 UTC)

P6.1 chunked+diet pass implemented (`73b0086`): repo_context capped at 4k
chars, diff split into ≤2 calls sized to half the model window. Live retest
on #271/#273 with `business_logic_pass_enabled=true`: **still timed out** —
"all 1 chunk call(s) failed (APITimeoutError 300s)". Even a ~15k-token
single call cannot complete on the free tier → bottleneck is provider
queue/throughput, not prompt size (trivial prompts answer in ~3s, a ~15k
synthetic prompt times out at 300s).

**Decision**: pass remains `enabled=false` default. Code is ready — re-enable
when a paid/faster model is configured (`business_logic_pass_model`). Every
review with the pass on wastes up to ~13min in timeouts otherwise.

Eval harness fixed same commit: `case_runner.py` CORPUS_PATH bug; structural
suites 9/9 PASS (50/50 checks); real-pipeline eval 4/4 PASS, recall 1.0,
avg judge 4.9 (consistent with prior runs).
