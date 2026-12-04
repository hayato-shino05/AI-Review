# Todo.md — Validation backlog (INCONCLUSIVE / REFUTED / unexplored)

Nguyên tắc: không promote lên PLAN.md cho tới khi có A/B proof trên corpus khó hơn.

## T1 — Corpus mở rộng — ✅ DONE (feat/corpus merged @ 85191b8)
- [x] Corpus cũ bão hòa → đã build `evals/corpus/review_cases_hard.json`: 14 cases từ bugfix commits thật (codegrove/EC-book/News-X reversed) + seeded multi-file/UI/business-logic/auth/perf cases + adversarial clean FP-XSS-01. Generator: `evals/corpus/gen_hard_cases.py`.
- [x] Baseline đo được: **P1 recall 3/5** — misses thật: CF-SIG-01 (cross-file signature break), EC-ROUTER-01 (class_exists + view-contract), DIM-UI-01 (PHP a11y). `evals/runner.py --corpus` flag wired.
- [ ] Outdated Rate metric (ByteDance) — chưa implement.

## T2 — Ensemble multi-pass (feat/re-ensemble merged @ e7d5a03)
- [x] Fuzzy dedup fix DONE: `merge_review_chunks` opt-in `fuzzy_key_issues` collapses reworded duplicates (unit-verified); chỉ ảnh hưởng ensemble path.
- [x] `EVAL_CASE_TIMEOUT_SECONDS` env override added (ensemble N calls > 480s default).
- [x] **Retest DONE → REFUTED** (2026-12-02, hard corpus 7-case subset, verifier=deepseek): passes=3 recall 4/5→4/5 (0 gain), wall ×2.3 (27→63min), judge 4.14→4.38. Cùng misses EC-ROUTER-01 + DIM-UI-01. Không có lý do bật `SHINO_REVIEW_PASSES>1`.
- [ ] Cost đã đo: ~2.5-3x LLM calls/review.

## T3 — Dimension review (feat/re-dims @ a362af6)
- [x] Coverage gap ROOT CAUSE found: KHÔNG phải pipeline bug — `get_pr_diff` surface đầy đủ `wishlist.php`; model-level gap vì base instructions thiếu UI/UX/a11y taxonomy → dimensions flag đúng là fix.
- [x] OFF-arm hard corpus: DIM-UI-01 FAIL 2.0 (a11y missed), DIM-BIZ-01 PASS 4.1, DIM-PERF-01 PASS 4.4, CF-SIG-01 PASS 5.0, EC-ROUTER-01 PASS 4.05, FP-XSS-01 PASS 5.0.
- [x] ON-arm partial: DIM-BIZ-01 PASS 4.7 với dimension findings (`[BLOCKING] Spec Violation`/`Missing Cap`); CF-SIG-01 review bắt đúng seeded bug (judge unobtained); còn lại infra-blocked.
- [x] **ON-arm DONE → REFUTED default-on** (2026-12-02, feat/re-dims @ 87cd5bd): EC-ROUTER-01 regression PASS 4.05→FAIL 1.9 (missed P1 #2), DIM-UI-01 vẫn FAIL 2.3 (a11y seeds vẫn miss — dimensions không surface được), DIM-PERF-01 +0.3 noise, FP-XSS-01 clean. Không evidence giúp, có regression signal → giữ `review_dimensions_enabled=false` (opt-in).
- [ ] ⚠️ Discovery: `settings_prod/.secrets.toml` load SAU root → override `ai_timeout`/`fallback_models` — edits vào root bị ignore cho các keys đó.

## T4 — Cross-file context (feat/re-crossfile merged @ c1c54dc)
- [x] Proof case PROVEN với verifier mạnh: fuzzyMatch signature break → diff-only INSUFFICIENT_EVIDENCE vs crossfile CONFIRMED 0.95 cite đúng `query-slice.ts:124`.
- [x] **Corpus ON run DONE → INCONCLUSIVE + confound** (2026-12-02, @ d81b13a): CF-SIG-01 flip FAIL 2.4→PASS 4.3 (nhưng symbols không có trong mapped repo → evidence có thể empty, flip có thể noise); DIM-UI-01 vẫn FAIL; EC-ROUTER-01 vẫn FAIL; **FP-XSS-01 regression PASS→FAIL 0.0** — 2 hallucinated findings lọt verifier deepseek. Confound: OFF-arm verifier=ultra, ON-arm verifier=deepseek (model_weak unset) → delta lẫn feature effect + verifier strength.
- [x] **Rerun ON+ultra DONE → PROVEN (caveat nhỏ)** (2026-12-02, @ 1812a93): FP-XSS-01 hồi PASS 5.0 → regression trước đúng là verifier-strength artifact, xác nhận same-model blind spot. CF-SIG-01 flip giữ PASS 3.4 dưới matched verifier. Caveat: CF-SIG-01 map sang /opt/codegrove thiếu TS symbols → một phần có thể generator variance; EC-ROUTER-01/DIM-UI-01 vẫn FAIL cả 2 arms (model-level, không liên quan crossfile). ON+ultra: P1 recall 4/5, FP=0, avg 4.36.
- [ ] Follow-up: rerun với repo map đúng symbols (hoặc case crossfile thuần trong cùng repo) để loại generator-variance caveat.
- [ ] gpt-4o-mini test: crossfile KHÔNG fix được false-REFUTED khi verifier yếu → model strength là binding constraint (ủng hộ model_weak upgrade/unset).

## T5 — Reflector verifier (feat/re-verifier merged @ d29de38)
- [x] Với verifier MẠNH (nemotron-3-ultra): outcome parity chính xác — 15 findings (5 TP + 10 FP) keep/drop giống hệt current mode; TOCTOU P1 KHÔNG bị false-REFUTED → feared regression bị bác bỏ.
- [x] **Hard-corpus A/B DONE** (2026-12-02, verifier=deepseek = prod config, @ d29de38): P1 recall current 3/5 vs reflector 3/5 — deltas per-case là pipeline noise (generator regenerate mỗi run), isolated verifier test: TP 5/5 cả 2 mode, FP drop current 4/10 > reflector 3/10 → **reflector không tốt hơn, giữ `SHINO_VERIFIER_MODE=current` default**. Verifier itself: enable by default, fail-open confirmed (chỉ 1 batch failure cả run).
- [x] Merge conflict resolved: tier/origin features + verifier mode giờ coexist (reflector mode bỏ qua tier prompt — fixed prompt).

## T6 — Confidence threshold + tiers (feat/confidence merged @ 47d0b42)
- [x] **Pre-existing tier PROVEN (directional)**: origin classification introduced/pre_existing/uncertain → `[Pre-existing]` header + P3 cap + loại khỏi blocking; opt-in `SHINO_PREEXISTING_TIER`/`preexisting_tier_enabled`, default off. 2 case mới PY-PREEXISTING-01/02.
- [x] Rubric-anchored verifier confidence **REFUTED**: anchors collapse mọi verdict về đúng 0.90 — tệ hơn prompt cũ (spread 0.30-1.0). Khuyến nghị: giữ origin tier, KHÔNG dùng rubric anchors.
- [ ] Confidence calibration trên corpus lớn hơn; per-category thresholds (Uber uReview).
- [ ] `num_max_findings` thực tế = 3 (docs cũ ghi 6 — cần sync).

## T7 — Model sensitivity (feat/models)
- [x] model_weak unset → verifier dùng primary deepseek + fallback chain (theo yêu cầu user: không hardcode model thứ hai). Trade-off: verifier cùng family với generator → blind spot tương quan; muốn verifier độc lập thì set model_weak về model khác family (opt-in).
- [ ] H1/H2 retest trên hard corpus sau quota reset (author-family attribution vẫn thiếu).

## T8 — Ops hygiene — ✅ DONE (feat/review-upgrades @ b224837 + fixes)
- [x] `evals/judge.py` hardcoded key → fix trong evalfix (merged).
- [x] `require_merge_recommendation=false` — CI gate `_ci_gate_review_signals` chưa proven → conservative; `require_risk_assessment`+`require_failure_modes` vẫn true.
- [x] `repo_memory/.circuit_state.json` → .gitignore.
- [x] tmp test files → `AI_REVIEW_ROOT` env override.
- [x] `PullRequestMimic.body` crash → getattr guard (9c32f7b).
- [x] static_triage systemd PATH: `_resolve_tool_exe` + `_argv_for` resolve qua venv sibling (fix cả symlink bug `.resolve()`→`.absolute()`).
- [x] model_weak: unset → primary+fallback chain (xem T7).
- [ ] Verify `bandit`/`ruff` resolve trong service context khi bật `static_triage_enabled` (code đã fix, cần smoke test live).
- [ ] Dọn worktrees `/opt/devbox/opt/AI-Review-wt/*` + `wt2/*` sau retests.
- [ ] Verifier nondeterminism: cân nhắc verify 2 lần cho findings quan trọng.

## T9 — Research backlog chưa explore (cần proof agent riêng)


- [x] **P3.7 Callee-context injection** (37d5d3c): `CALLEE CONTEXT:` section trong REPO KNOWLEDGE — resolve `X::y()`/`new X()`/module.func từ added lines → signature + body excerpt (cap 6 callees/4k chars). Smoke-verified trên PHP diffs.
- [x] **P3.8 Repo index + clone persistence** (37d5d3c): `_RepoIndex` disk cache per repo+sha (TTL 6h) + clone reuse; smoke 0.31s→0.03s.
- [x] **Clone fallback cho repo_knowledge** (1dac9c2): webhook path giờ dùng shared clone cache thay API fetches.
- [x] **P3.9+ Gap còn lại vs Cubic**: frontend/business-logic semantic bugs (fulfillHold staff-account, returned-loan buttons, pagination selection) — cần frontend→backend route resolution hoặc agentic pull-context. Eval PR#271-273: overlap thấp, Cubic vẫn dẫn ở functional correctness. → **P3.13/14 ARC + P3.15 verifier repo-evidence đã thu hẹp gap** (round-2: #273 P1-class bắt được); phần còn lại → P4.1.

### P4 — Intent/business-flow gap (feat/p4-intent-gap, Draft PR#16)

- [x] **P4.1 Business-logic second pass** (f2bfecf): `algo/business_logic_review.py` — opt-in pass săn UI/API contract mismatch, batch-vs-per-item semantics, state loss across pagination/refetch, existence-only frontend gates, stuck-UI error paths; merge trước verifier + dedup. **`business_logic_pass_enabled=false`** — live evidence: free-tier TimeoutError → fail-open (round-3 #271/#273 main-pass only). Pending: re-benchmark với model nhanh/trả phí.
- [x] **P4.2 Repo learnings loop v1** (ce14439): `algo/repo_learnings.py` — capture human replies tới findings (review_comment + issue_comment webhooks) → per-repo JSONL + sentiment heuristic → inject TEAM FEEDBACK vào prompt. **`learnings_enabled=false`** — chờ prod data tích lũy.
- [x] **P5 Coalescing review scheduler** (92819e4): concurrent triggers per PR fold thành 1 pending rerun + queued-ack + retrigger failure notice — verified live ("Retrigger coalesced into pending rerun").
- [x] **Token-budget repo-context shedding** (9cf6351): prompt vượt `max_model_tokens` → shed repo_context progressive (gitnexus → API route → callee → excerpts → project context → deterministic checks) rồi refit — verified live, fired 5× trên PR#271.
- [ ] **Pending**: benchmark P4.1 với paid/faster model trước khi bật default; đo learnings acceptance-rate trên prod; Cubic vẫn dẫn ở semantic frontend/business-flow (pagination selection, per-item condition) — cần agentic pull-context hoặc micro-agent role split nếu P4.1 không đủ.

### Wave-1 execution results (feat/* branches, chờ merge quyết định)
- [x] **Learnings loop PROVEN** → merged (feat/learnings @ e6415fd): cross-repo memory leak fix + review_commands upgrade wiring.
- [x] **Structured reasoning JSON REFUTED** (feat/reasoning @ 2a4d438): Cubic claim không tái hiện — FP-CLEAN-01 false-positive 3/4 ON vs 0/4 OFF, judge 4.07 vs 4.83. Giữ opt-in off.
- [x] **Trivial triage opt-in** (feat/triage @ 2a96aab): hoạt động đúng nhưng net token-negative trên diff nhỏ — chỉ đáng trên PR lớn; classifier precision risk đã fix.
- [x] **Output discipline INCONCLUSIVE** (feat/discipline @ eec37b3): directional positive (findings ≤ OFF, drop chỉ secondary, nhanh ~15%) — chờ hard corpus retest.
- [x] **Diff structuring INCONCLUSIVE** (feat/diffstruct @ 8f7f262): move-noise không giảm; insight — lever là prompt-side ("không report pre-existing trong MOVE-ONLY files") không phải reorder.
- [x] **Pre-existing tier** → merged opt-in (feat/confidence, xem T6).

### Backlog chưa thử
- [ ] TREX-style runtime validation (Baz sandbox, Greptile TREX): cài deps + chạy app + browser test — nặng nhất, ROI cao nhất cho UI bugs.
- [ ] Recursive summarization / review memory across pushes (CodeRabbit) — cho large PRs.
- [ ] Risk-tier routing trước deep review (Meta RADAR percentile gates; quickwins Q3 mechanism sẵn).
- [ ] Per-finding confidence + severity tier "pre-existing issue" (Anthropic purple, Cubic confidence JSON, Baz verdicts Confirmed/Refuted/Insufficient).
- [ ] Eval honesty upgrades: ReviewBench-style grounded-F1, label own PRs (Greptile protocol), dogfooding accept/reject flywheel (Graphite/Braintrust).
- [ ] Diff restructuring: regroup edits by logic + dedup copy/move (Devin Review) — rẻ, giảm noise.
- [ ] Ticket-aware validation: Jira/issue acceptance criteria → requirement traceability (Qodo).
- [ ] "Pull don't push" agentic context retrieval (Cubic) vs pre-stuffed prompts.
- [ ] MCP gateway cho intent context (Greptile step 4, Augment Context Engine MCP).
- [ ] Thorough/Precise review styles (Augment P/R dial).
- [ ] Risk-scored PR triage + auto-approve low-risk (LiveReview — modeled on Meta RADAR; closest to new paradigm).
- [ ] Logic-gap detection: PR description/issue promises vs implemented code (Codacy); missing-test-for-critical-function detection.
- [ ] Steps-of-reproduction + exportable "prompt for AI agent" per finding (CodeAnt UX).
- [ ] Follow-up reviews: re-check earlier findings on synchronize, verify fixes landed (GitLab Duo Flow, Copilot agentic).
- [ ] Symbolic-engine verification of suggested fixes before posting (Snyk hybrid) — hallucination filter on remediation.
- [ ] Accept/reject learning loop (Kodus, Augment, Greptile review history, Semgrep Memories) — đã có `learned-invariants` hook, cần eval.
- [ ] **Outdated Rate metric** (BitsAI-CR): đo suggestion được adopt trong commits sau — production eval signal tốt hơn LLM-judge cho flywheel. Rẻ để implement: join findings với git log sau merge.
- [ ] **Deterministic rules + LLM hybrid** (Kuaishou 1,100+ rules + BadCase library; BitsAI RuleChecker): evidence hội tụ — pure-LLM review cap ~10% adoption ở scale công nghiệp. Ta đã có static_triage + severity.py — hướng này là mở rộng rules layer.
- [ ] **Mixture-of-Prompts + routing** (Huawei iCodeReviewer): prompt experts per issue-type, route chỉ relevant experts → cắt FP hallucination. F1 63.98%, 84% acceptance production.
- [ ] **Multi-role review** (Kuaishou Reviewer/Meta-Reviewer/Validator/Translator; Tencent multi-role CR agent): ablation shows validator helps CPI hurts KBI — cần study trước khi adopt.
- [ ] **AST code slicing "Left Flow"** (Kuaishou ICML'25): context extraction bằng AST slice thay naive diff-window — validated ~10x baselines.
- [ ] **Benchmark-as-reward-signal** (ContextCRBench → +61.98% self-evolving): closed-loop eval→improvement pipeline.
- [ ] **AACR-Bench annotation recipe**: AI-assisted + human-expert-verified → 285% more latent-defect coverage vs raw PR comments — recipe tốt hơn scrape PR comments cho corpus T1.
- [ ] Review trong proprietary/internal Git hosts (Tencent 工蜂, JD Coding) — pattern webhook→review agent, applicable nếu repo không public.

### Bổ sung từ audit cross-check (các mechanism sót lại)

- [ ] **Repo graph / codebase semantic index** (Greptile core moat: AST→docstrings→embeddings; Augment Context Engine): khác biệt lớn nhất vs diff-only review — heaviest lift, nhưng là thứ duy nhất giải thích "bugs invisible from diff". Lộ trình khả thi: bắt đầu bằng symbol index (tree-sitter) + embedding retrieval thay vì full graph.
- [ ] **Related/similar PR retrieval** (Graphite): gửi related PRs + related codebase sections vào review request — precedent-aware review.
- [ ] **Cross-repository context** (Copilot, preview): search related public repos cho dependents/docs.
- [ ] **Structured reasoning JSON per finding** (Cubic): emit `{"reasoning","finding","confidence"}` trước finding → tracing decision logic cắt FP 51% qua 3 arch revisions. Rẻ để thử — chỉ đổi output schema.
- [ ] **Dual-model trivial-vs-complex triage** (CodeRabbit): cheap model classify diff trivial (docs/renames) → skip ~50% cost. Khác model_routing (size-based) — đây là content-based.
- [ ] **Semi-formal reasoning prompting** (arXiv 2603.01896): explicit premises + execution-path traces + formal conclusions — patch-equivalence 78%→88%.
- [ ] **Output discipline** (Coval): constrained read-only agent, findings chỉ trên changed lines, MAX 3 findings, "usually silent" posture — chống noise bằng kỷ luật output thay vì filter sau.
- [ ] **Incremental/delta review** (Bito): chỉ review changes kể từ lần review trước — giảm cost + noise trên push liên tiếp.
- [ ] **Pre-PR fast check tier** (Devin SWE-check): purpose-trained/nhỏ model check local trước khi PR mở — two-tier fast→deep.
- [ ] **Review depth tiers per repo** (Anthropic Quick/Standard/Deep; Greptile 1/3/10 credits): config per-repo độ sâu review — gắn với risk-tier routing.
- [ ] **Checklist-based auditable coverage** (review-code.dev): fixed rule-category checklist, report categories đã check — auditability thay vì freeform.
- [ ] **Textual context > code context** (ContextCRBench finding): prioritize issue/PR description vào prompt — củng cố ticket-aware validation, rẻ.

### P3 — Close the Cubic gap (repo-context verification, từ head-to-head PR#270)

Evidence: Cubic tìm 4 repo-context P0/P1 mà reviewer miss (missing `Reservation.php`, sai tên cột `available_copies`, `Book::find` trả array, thiếu route) — gap là repo context, không phải reasoning. Xem PLAN.md P3.

- [x] **P3.1 Repo knowledge index**: `algo/repo_knowledge.py` (commit 101137e, merged f0bc102) — extract refs từ diff → MISSING/RESOLVED report → inject `repo_context` prompt var. `.gitnexus` KHÔNG có trên test repos → filesystem/provider-API fallback. Còn đo recall.
- [x] **P3.2 Deterministic existence verification**: `algo/existence_check.py` (commit 22bcc39, merged 9989b0c) — pre-review scan added lines (PHP/JS/TS imports, `new X`, `X::`, routes, SQL tables) → inject [P1] findings; post-review `verify_finding_claims`. 6 pytest pass; finding text English-only (chưa i18n).
- [x] **P3.3 Crossfile context vào webhook path**: `crossfile_context_enabled` + `crossfile_context_repos` settings (merged f0bc102). Caveat: cần local checkout → inert trên pure-API webhook.
- [x] **P3.4 Corpus case**: thêm case PR tham chiếu model/column/route không tồn tại vào `review_cases_hard.json` (REPOCTX-01, fixture `evals/corpus/fixtures/repocontext-01.diff`). Còn đo recall trước/sau P3.1+P3.2.
- [x] **P3.5 Prod verify**: PR#270 run cuối (20:50) — **4/4 Cubic classes bắt được**: [P1] missing Reservation.php, [P1] column mismatch available_copies, [P1] array/object confusion Book::find, [P2] missing route registration. 10 findings total, injected dedup sạch (1/class/file), không FP mới.
- [x] **P3.6 Repo-context checks** (a388f4f + cfec628 + 7417c0f): column/property vs model fillable, array-return finder shape, route registration — deterministic trong existence_check, settings-gated, 15 pytest pass.
- [x] Fix phát sinh: repo_knowledge bỏ qua PR-added files (54ef888) + get_pr_file_paths trả objects (548e784) + dedup key nuốt injected findings (cfec628) + per-line dup collapse (7417c0f).
