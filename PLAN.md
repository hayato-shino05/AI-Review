# PLAN.md — AI-Review Upgrade Plan (proof-gated)

Branch: `research/review-upgrade-plan`
Rule: chỉ items **PROVEN** bằng A/B trên eval corpus / real diff mới được ghi vào đây.
INCONCLUSIVE/REFUTED → xem `Todo.md`.

Baseline (evalfix, commit `12f43fa`): structural 9/9 suites PASS (50/50 checks), judged pipeline 6/6 (P=R=F1=1.0), `evals/runner.py` corpus 4/4 — P1 recall 3/3, FP=0, judge 5.0.

---

## P0 — Đã merge vào feat/review-upgrades

### 1. Eval infrastructure repair — PROVEN
- 3 spec files thiếu đã tạo, `evals/judge.py` key từ secrets, `harness_eval.js` worktree-aware.
- Evidence: 50/50 structural checks PASS; corpus baseline đo được.

### 2. Hard eval corpus (T1) — DONE
- `evals/corpus/review_cases_hard.json`: 14 cases từ bugfix commits thật + seeded bugs đa dạng; baseline **P1 recall 3/5** — misses thật đã xác định (CF-SIG-01, EC-ROUTER-01, DIM-UI-01). `--corpus` flag trong runner.

### 3. Learnings loop — PROVEN + 2 bug fixes (feat/learnings merged)
- Cross-repo memory leak fix (repo slug scoping) + `review_commands` path giờ chạy `apply_review_upgrade`.
- A/B: seeded invariant → suppression hoạt động đúng.

### 4. Pre-existing finding tier — PROVEN directional (opt-in)
- `SHINO_PREEXISTING_TIER`: origin introduced/pre_existing/uncertain → `[Pre-existing]` + P3 + non-blocking.
- Caveat: rubric confidence anchors REFUTED (collapse về 0.9) — không dùng.

### 5. Static-triage corroboration — PROVEN (opt-in, default OFF)
- Wire `static_triage.py` + fixes; systemd PATH resolution hoàn chỉnh.
- Evidence: 2/3 findings corroborated trên real diff; 6/6 wiring tests pass.
- Rollout: bật pilot repo sau smoke test `bandit`/`ruff` trong service context.

### 6. Ops hygiene — DONE
- `PullRequestMimic.body` fix; circuit_state gitignore; `require_merge_recommendation=false` (CI gate conservative); tmp test paths.

### 7. Model architecture — theo user requirement
- `model_weak` unset → mọi task (review, verifier, judge) dùng primary→fallback chain. Trade-off: verifier cùng family với generator.
- `fallback_models` vẫn là OpenRouter free — cân nhắc thêm tokenrouter models vào chain (đa dạng provider, tránh single-quota failure).

---

## P1 — Mechanism verified, chưa bật (config-gated sẵn)

### 5. Model routing by diff size — mechanism PROVEN, benefit UNPROVEN
- `model_routing.py route_primary_model` hoạt động thật (verify live: 1-hunk→cheap, 18-hunk→primary), được prepend vào `effective_chain` tại pr_processing.py:891-905.
- Hiện `enable=false, rules=[]`. Bật chỉ cần config rules — nhưng chưa có effort-tier concept và chưa chứng minh benefit (mọi model đều free-tier).
- Giữ disabled cho tới khi có model trả phí / cost data.

---

## P2 — Validation backlog (INCONCLUSIVE / REFUTED / unexplored)

Từ research (Greptile/Cubic/Qodo/Anthropic/Meta/Google/Baz/Chinese ecosystem...), các hướng có evidence bên ngoài nhưng chưa test trên hệ thống mình. Chi tiết đầy đủ + evidence links: xem `Todo.md` T1-T9 và `research/`.

### Đã thử — INCONCLUSIVE/REFUTED (branches trong bảng dưới)
- Multi-pass ensemble + permuted ordering (SWR-Bench +43% F1 claim) — INCONCLUSIVE, fuzzy dedup fixed, chờ hard-corpus retest.
- Dimension-specialized review (business-logic/UI-UX/perf) — INCONCLUSIVE, retest pending.
- Cross-file caller context cho verifier — proof-case PROVEN với verifier mạnh, corpus ON pending.
- Diff-only reflector verifier (AACR-Bench style) — parity với verifier mạnh, chờ hard-corpus A/B.
- Confidence threshold sweep — INCONCLUSIVE; rubric anchors REFUTED.
- Model sensitivity/inversion — INCONCLUSIVE.
- Structured reasoning JSON (Cubic) — **REFUTED** trên stack này.
- Trivial triage (CodeRabbit) — opt-in, net-negative trên diff nhỏ.
- Output discipline (Coval) — INCONCLUSIVE directional positive.
- Diff structuring (Devin) — INCONCLUSIVE leaning negative.

### Chưa thử — context/retrieval (moat lớn nhất)
- Repo graph / codebase semantic index (Greptile AST→embeddings, Augment Context Engine) — lộ trình: tree-sitter symbol index + embedding retrieval.
- Related/similar PR retrieval (Graphite); cross-repository context (Copilot).
- "Pull don't push" agentic retrieval (Cubic); MCP gateway intent context (Greptile/Augment).
- AST code slicing "Left Flow" (Kuaishou ICML'25); textual context > code context (ContextCRBench).

### Chưa thử — verification/precision
- TREX-style runtime validation (Baz/Greptile); symbolic fix verification (Snyk).
- Structured reasoning JSON per finding {reasoning,finding,confidence} (Cubic — FP -51%).
- Semi-formal reasoning prompting (arXiv 2603.01896 — patch-equivalence 78→88%).
- Per-finding confidence + "pre-existing issue" severity tier (Anthropic/Cubic/Baz).
- Output discipline: max findings, changed-lines only, silence bias (Coval).
- Checklist-based auditable coverage (review-code.dev).

### Chưa thử — architecture/orchestration
- Multi-role review (Kuaishou/Tencent); mixture-of-prompts + routing (Huawei iCodeReviewer).
- Deterministic rules + LLM hybrid mở rộng (Kuaishou 1,100+ rules + BadCase library).
- Dimension specialists; Thorough/Precise review styles (Augment P/R dial).
- Review depth tiers per repo (Anthropic Quick/Standard/Deep; Greptile credits).
- Risk-tier routing trước deep review (Meta RADAR funnel; LiveReview auto-approve).
- Follow-up reviews re-check findings on synchronize (GitLab Duo Flow, Copilot).
- Incremental/delta review since last review (Bito); pre-PR fast check tier (Devin SWE-check).

### Chưa thử — product/UX
- Logic-gap detection: PR promises vs code (Codacy); missing-test-for-critical-function.
- Steps-of-reproduction + exportable agent prompt per finding (CodeAnt).
- Learnings/memories loop (Semgrep/CodeRabbit/Augment/Kodus/Greptile).
- Ticket-aware validation: issue/PR acceptance criteria traceability (Qodo).
- Diff restructuring: regroup edits by logic, dedup moves (Devin Review).
- Review trong proprietary Git hosts (Tencent 工蜂 pattern — webhook→agent).

### Chưa thử — eval/flywheel
- Outdated Rate metric (BitsAI-CR) — suggestion adoption trong commits sau.
- Benchmark-as-reward-signal closed loop (ContextCRBench +61.98%).
- AACR-Bench annotation recipe cho corpus T1 (+285% latent-defect coverage).
- Eval honesty: ReviewBench grounded-F1, label own PRs, dogfooding accept/reject flywheel.
- Dual-model trivial-vs-complex triage (CodeRabbit — ~50% cost cut).

### Infra/ops cần trước (từ Todo T8)
- Corpus mở rộng T1 — BLOCKER cho mọi recall claim.
- Quyết định `.secrets.toml` CI-gate flags; upgrade `model_weak`; dọn worktrees; fix `PullRequestMimic.body` bug; verifier nondeterminism; PATH check cho static tools trong systemd.

---

## Proof branches chưa merge (tham khảo, không vào plan tới khi retest)

| Branch | Commit | Trạng thái |
|---|---|---|
| `proof/ensemble` | 9e874f7 | INCONCLUSIVE — chờ corpus T1 + fuzzy dedup fix |
| `proof/dimensions` | bac9e6c | INCONCLUSIVE — chờ corpus T1 |
| `proof/verifier` | 13db7c4 | REFUTED trên weak model — opt-in off |
| `proof/crossfile` | 974cb6b | INCONCLUSIVE — cần verifier-model gate |
| `proof/models` | fc662b4 | Chỉ artifacts eval — recommendation đã vào P0.4 |
