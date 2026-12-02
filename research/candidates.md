# Candidate Upgrades — Evidence Synthesis (pre-proof)

Sources: Greptile deep-dive, competitors scan, academic survey, builders' eng posts,
content-library brief, codebase audit. Only items with external evidence listed;
proof phase decides inclusion in PLAN.md.

## A. Finding-quality pipeline

| # | Candidate | Evidence | Cost | Proof plan |
|---|---|---|---|---|
| A1 | Independent diff-only reflector upgrade: verifier sees ONLY diff+finding, asks "direct counter-evidence?" (AACR-Bench Independent Reflection; Baz falsification checks) | OpenCodeReview SEM-F1 25.1 vs 11.57, P 33.9 vs 7.2; Baz "every concern carries falsification checks" | Low — finding_verifier.py exists | A/B on eval corpus + seeded cases |
| A2 | Multi-pass review aggregation / permuted diff ordering + majority vote (SWR-Bench +43% F1; Bugbot 40 experiments, resolution 52→70%) | SWR-Bench arXiv 2509.01494; cursor.com/blog/building-bugbot | Med — N LLM calls per review | A/B corpus: 1-pass vs 3-pass merge |
| A3 | Wire static_triage.py (eslint/bandit/semgrep/ruff + match_llm_finding) — 900 lines dead code | GEODES MSR'25 hybrid analyzers; DeepSource model; our own dead module | Low-med | Unit test + run on test repos |
| A4 | Dimension-specialized prompt passes (correctness/security vs perf vs maintainability vs UI/UX) merged + deduped | MARG generic 60%→29%; Cubic micro-agents; iCodeReviewer CWE +F1; counter-evidence: single-agent OK → prompts not orchestration | Med | A/B corpus per dimension |
| A5 | Business-logic + UI/UX + a11y review dimensions (user requirement) | Qodo requirement-gap findings; Baz spec reviewer; ux-ui skill rubric exists locally | Med | New seeded cases on News-X/EC-book UI code |
| A6 | Cross-file caller/callee context for findings (bounded lookup, not whole-repo) | Greptile graph; OpenCodeReview grounded review; ContextCRBench textual>code context | Med-high | Construct caller-break case, measure detection |
| A7 | Enrich linked-issue context: full body not just title+AC lines | ContextCRBench (ByteDance): textual context biggest lever | Low | Diff test on PRs with issues |
| A8 | Model inversion: detect author model → route different reviewer family | Greptile model-inversion research (+~10% catch cross-family) | Low | Eval same corpus, 2 models |

## B. Noise / trust

| # | Candidate | Evidence | Cost | Proof plan |
|---|---|---|---|---|
| B1 | Embedding-similarity suppression vs downvoted comments (block if ≥3 similar downvotes) | Greptile "How to Make LLMs Shut Up": addressed 19%→55% in 2 weeks | Med — needs comment embeddings store | Unit test with synthetic feedback |
| B2 | Confidence threshold tuning per finding category (Uber uReview pattern) | uReview blog; our gate exists at flat 0.4 | Low | Corpus sweep thresholds |
| B3 | Severity rubric separation: dedicated severity pass vs inline assertion | CodeReviewBench recall flat across severities; AACR-Bench separate axes | Low-med | Eval severity accuracy |
| B4 | Eval infra repair: missing structural spec files → suites FAIL | audit finding (evals/runs report) | Low | Run harness_eval green |

## C. Context / knowledge

| # | Candidate | Evidence | Cost | Proof plan |
|---|---|---|---|---|
| C1 | Repo knowledge base artifact (architecture doc + risk areas + reverts) injected into review | Greptile KB; Augment Context Lineage | Med | Generate for test repo, eval delta |
| C2 | Retrieved similar past review comments (RAG over merged PR history) | RAG-Reviewer/RARe +1.67% EM, +24% low-freq tokens | Med-high | Offline eval on repo_memory |
| C3 | Commit-history/blame context for touched lines | Greptile v3 uses git history | Med | Pilot on one repo |
| C4 | CI status / check-run context in review | Qodo ticket context; our check_run events unhandled | Med | Feasibility spike |

## D. Product / output

| # | Candidate | Evidence | Cost | Proof plan |
|---|---|---|---|---|
| D1 | Enable risk_level/merge_recommendation/failure_modes schema fields (exist, off by default) | cubic merge-confidence; RADAR risk calibration | Low | Config flip + eval |
| D2 | Sequence diagram for API-flow changes (describe) | CodeRabbit sequence diagrams | Low | Inspect describe output on API PR |
| D3 | Review-effort tiers by PR size/risk (route cheap↔strong model) | Greptile tiers; Macroscope auto-tune | Low-med | model_routing exists — extend |
| D4 | "Addressed" detection: later commits touching finding lines → mark resolved | Greptile addressed detection; Bugbot resolution metric | Med | review_finding_state exists — extend |
| D5 | Runtime validation lite: run tests/build in sandbox for high-risk PRs | TREX +20% bugs (vendor); Baz spec reviewer | High | Pilot: npm test on codegrove PR |

## E. Explicitly NOT pursued (evidence against or too costly now)

- Full agentic loop w/ tools (single-agent ReAct matched multi-agent — arXiv 2611.23283); revisit after A-series lands.
- TREX-style browser E2E (infra cost prohibitive for now).
- Full upstream re-sync to The-PR-Agent v0.50 (breaking changes; fork diverged intentionally).
- Multi-agent debate/orchestration (counter-evidence above).
