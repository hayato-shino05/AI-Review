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
- Multi-pass ensemble + permuted ordering — **REFUTED** (2026-12-02): passes=3 recall 4/5→4/5, wall ×2.3. Fuzzy dedup fix merged, giữ opt-in.
- Dimension-specialized review — **REFUTED default-on**: EC-ROUTER-01 regression 4.05→1.9, a11y vẫn miss. Giữ `review_dimensions_enabled=false` opt-in.
- Cross-file caller context cho verifier — **PROVEN** (2026-12-02, ON+ultra arm): FP-XSS-01 sạch, CF-SIG-01 flip PASS dưới matched verifier, P1 recall 4/5 FP=0. Caveat: CF-SIG-01 repo-map thiếu symbols → một phần generator variance; opt-in `SHINO_CROSSFILE_CONTEXT`.
- Diff-only reflector verifier — **không tốt hơn current**: corpus A/B recall ngang nhau, isolated FP-drop current 4/10 > reflector 3/10. Giữ `SHINO_VERIFIER_MODE=current`; verifier enable by default.
- Confidence threshold sweep — INCONCLUSIVE; rubric anchors REFUTED.
- Model sensitivity/inversion — INCONCLUSIVE; H1/H2 pending.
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
- Semi-formal reasoning prompting (arXiv 2603.01896 — patch-equivalence 78→88%).
- ~~Structured reasoning JSON~~ REFUTED; ~~per-finding confidence rubric~~ REFUTED (anchors collapse); ~~pre-existing tier~~ merged opt-in; ~~output discipline~~ INCONCLUSIVE.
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
- ~~Learnings/memories loop~~ PROVEN+merged; cần eval acceptance-rate trên prod.
- Ticket-aware validation: issue/PR acceptance criteria traceability (Qodo).
- ~~Diff restructuring~~ INCONCLUSIVE; prompt-side "no pre-existing in MOVE-ONLY" là lever tiếp theo.
- Review trong proprietary Git hosts (Tencent 工蜂 pattern — webhook→agent).

### Chưa thử — eval/flywheel
- Outdated Rate metric (BitsAI-CR) — suggestion adoption trong commits sau.
- Benchmark-as-reward-signal closed loop (ContextCRBench +61.98%).
- AACR-Bench annotation recipe cho corpus T1 (+285% latent-defect coverage).
- Eval honesty: ReviewBench grounded-F1, label own PRs, dogfooding accept/reject flywheel.
- ~~Dual-model trivial triage~~ opt-in INCONCLUSIVE (net-negative trên diff nhỏ).

### Infra/ops cần trước (từ Todo T8)
- ~~Corpus mở rộng T1~~ DONE (hard corpus 14 cases, P1 recall baseline 3/5).
- ~~Quyết định `.secrets.toml` CI-gate flags~~ DONE (`require_merge_recommendation=false`); ~~`model_weak`~~ DONE (unset); ~~`PullRequestMimic.body`~~ DONE.
- Còn: verify bandit/ruff trong systemd context; dọn worktrees; verifier nondeterminism (verify-2-lần cho findings quan trọng); H1/H2 model sensitivity retest.

**Evidence mới từ wave-2**: same-model verifier blind spot là THẬT — FP-XSS-01 clean case lọt 2 hallucinated findings khi verifier=deepseek (cùng generator), trong khi ultra-verifier refute được. Nếu FP rate tăng trên prod → cân nhắc set `model_weak` về model khác family (opt-in).

---

## P3 — Close the Cubic gap (repo-context verification)

Head-to-head evidence (library-management PR#270, 2026-12-02): trên cùng 1 diff, Cubic tìm được 4 lỗi repo-context severity P0/P1 mà reviewer miss hoàn toàn — tất cả đều là lớp bug **không thể thấy từ diff alone**:

| Cubic finding | Loại | Tại sao miss |
|---|---|---|
| `app/Models/Reservation.php` không tồn tại → `require_once` fatal | missing file | diff-only không biết repo tree |
| `books.available_copies` sai tên cột (schema dùng `available_quantity`) | wrong identifier | cần schema/model context |
| `Book::find()` trả array, không phải object → `$book->available_copies` luôn null | wrong assumption về API | cần signature của `Book::find` |
| Không có route registration → endpoints 404 | missing wiring | cần routes config |

Trong khi đó reviewer bắt tốt bug trong-diff (SQLi, race condition, IDOR, missing import). **Gap = repo context, không phải reasoning.**

### P3.1 — Repo knowledge index (moat, ưu tiên cao nhất)
- `.gitnexus` index đã tồn tại trên library-management (14,224 symbols, 34,600 relationships, 619 flows) — **tận dụng ngay**, không cần xây mới. `shino_context_enricher` query GitNexus `context`/`query`/`impact` cho các file trong diff → inject symbols/routes/schema liên quan vào prompt trước review.
- Fallback cho repo không có index: tree-sitter symbol index đơn giản (files/classes/functions) + ripgrep-based identifier existence check.
- Deliverable: `algo/repo_context.py` — input diff filenames → output context block (definitions, call sites, schema/routes hints) append vào `extra_instructions` hoặc patch context.

### P3.2 — Deterministic existence verification (precision, không cần LLM)
- Pre-review check (engine-side, trước khi gọi LLM): với mỗi identifier mới xuất hiện trong diff (class names, `Model::`, column names, route paths), verify tồn tại trong repo index → inject cảnh báo "identifier X không tìm thấy trong repo" vào prompt hoặc tự tạo finding P1.
- Post-review check: mỗi finding claim "X is undefined/missing/not registered" → verify ngược lại repo index trước khi publish (chặn cả hallucination lẫn miss).
- Đây là lớp Cubic thắng nhờ repo scan — implement được deterministic, rẻ, không tốn token.

### P3.3 — Wire crossfile context vào webhook path
- `SHINO_CROSSFILE_CONTEXT` hiện opt-in qua env — chuyển sang per-repo settings (`.pr_agent.toml` hoặc repo_memory config) để bật riêng repo có index tốt.
- Verify `SHINO_CROSSFILE_REPO` resolution hoạt động trên webhook server (env vars có được set không — learnings agent từng phát hiện env unset → glob-all fallback; cần repo-slug wiring tương tự).

### P3.4 — Corpus case mới
- Thêm case vào `evals/corpus/review_cases_hard.json`: PR tham chiếu model/file/column không tồn tại + thiếu route (mô phỏng PR#270) → đo recall trước/sau P3.1+P3.2.

### P3.5 — Verify trên prod
- Enable P3.1+P3.2 cho `hayato-shino05/library-management` (có sẵn .gitnexus) → retrigger PR#270-style diff → so findings với Cubic baseline (4 repo-context bugs).

**Success criteria**: bắt được ≥3/4 repo-context bug classes của Cubic trên test PR, FP không tăng trên FP-XSS-01 adversarial case.

---

## Proof branches — trạng thái merge

| Branch | Commit | Trạng thái |
|---|---|---|
| `feat/re-ensemble` | e7d5a03 | **MERGED** — REFUTED recall gain, fuzzy dedup fix giữ lại |
| `feat/re-dims` | 87cd5bd | **MERGED** — REFUTED default-on, flag opt-in off |
| `feat/re-verifier` | d29de38 | **MERGED** — current mode default; reflector opt-in |
| `feat/re-crossfile` | d81b13a+1812a93 | **MERGED** — PROVEN (ON+ultra), opt-in `SHINO_CROSSFILE_CONTEXT` |
| `feat/discipline` | eec37b3 | Chưa merge — INCONCLUSIVE directional+ |
| `feat/triage` | 2a96aab | Chưa merge — opt-in net-negative nhỏ |
| `feat/diffstruct` | 8f7f262 | Chưa merge — INCONCLUSIVE leaning negative |
| `feat/reasoning` | 2a4d438 | Chưa merge — REFUTED, opt-in off |
| `feat/models` | fc662b4 | Chỉ artifacts eval — recommendation đã vào P0.4 |
