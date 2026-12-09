# Todo.md — Validation backlog (INCONCLUSIVE / REFUTED / unexplored)

Nguyên tắc: không promote lên PLAN.md cho tới khi có A/B proof trên corpus khó hơn.

## T1 — Corpus mở rộng — ✅ DONE (feat/corpus merged @ 85191b8)
- [x] Corpus cũ bão hòa → đã build `evals/corpus/review_cases_hard.json`: 14 cases từ bugfix commits thật (codegrove/EC-book/News-X reversed) + seeded multi-file/UI/business-logic/auth/perf cases + adversarial clean FP-XSS-01. Generator: `evals/corpus/gen_hard_cases.py`.
- [x] Baseline đo được: **P1 recall 3/5** — misses thật: CF-SIG-01 (cross-file signature break), EC-ROUTER-01 (class_exists + view-contract), DIM-UI-01 (PHP a11y). `evals/runner.py --corpus` flag wired.
- [x] Outdated Rate metric (ByteDance) — implemented (585440c): `OUTDATED_RATE` log metric emitted mọi run; `outdated_rate_footer_enabled=false` opt-in footer; join findings↔post-merge commits còn thiếu (P1-7).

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
- [ ] Confidence/severity calibration per-category (Uber uReview) — **UNBLOCKED**: corpus 24-case + `algo/severity.py` P0-P3 + verifier kept-set sẵn (AtoZ next-up, xem PLAN.md P6).
- [x] `num_max_findings` thực tế = 3 — README.md đã sync (README.md:252 ghi `num_max_findings = 3`).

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

- [x] **P4.1 Business-logic second pass** (f2bfecf): `algo/business_logic_review.py` — opt-in pass săn UI/API contract mismatch, batch-vs-per-item semantics, state loss across pagination/refetch, existence-only frontend gates, stuck-UI error paths; merge trước verifier + dedup. **`business_logic_pass_enabled=false`** — live evidence: free-tier TimeoutError → fail-open (round-3 #271/#273 main-pass only); round-4 PROVEN non-viable kể cả chunk+diet (90870fd).
- [x] **P4.2 Repo learnings loop v1** (ce14439): `algo/repo_learnings.py` — capture human replies tới findings (review_comment + issue_comment webhooks) → per-repo JSONL + sentiment heuristic → inject TEAM FEEDBACK vào prompt. **`learnings_enabled=true`** (bật ec2c37e) — đang inject; còn đo acceptance-rate trên prod data.
- [x] **P5 Coalescing review scheduler** (92819e4): concurrent triggers per PR fold thành 1 pending rerun + queued-ack + retrigger failure notice — verified live ("Retrigger coalesced into pending rerun").
- [x] **Token-budget repo-context shedding** (9cf6351): prompt vượt `max_model_tokens` → shed repo_context progressive (gitnexus → API route → callee → excerpts → project context → deterministic checks) rồi refit — verified live, fired 5× trên PR#271.
- [ ] **Pending**: ~~benchmark P4.1~~ → round-4 PROVEN non-viable trên free tier (90870fd, kể cả chunk+diet 73b0086) — chỉ revisit với paid/faster model (P2-1); ~~đo learnings~~ → `learnings_enabled=true` live (ec2c37e), còn đo acceptance-rate trên prod; Cubic vẫn dẫn ở semantic frontend/business-flow → P2-2 agentic pull-context verifier là lever chính.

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
- [~] Per-finding confidence + severity tier "pre-existing issue" — partially DONE: `algo/severity.py` P0-P3 + Security badge live, pre-existing tier opt-in merged (T6); per-category calibration còn mở (UNBLOCKED).
- [ ] Eval honesty upgrades: ReviewBench-style grounded-F1, label own PRs (Greptile protocol), dogfooding accept/reject flywheel (Graphite/Braintrust).
- [ ] Diff restructuring: regroup edits by logic + dedup copy/move (Devin Review) — rẻ, giảm noise.
- [ ] Ticket-aware validation: Jira/issue acceptance criteria → requirement traceability (Qodo).
- [ ] "Pull don't push" agentic context retrieval (Cubic) vs pre-stuffed prompts.
- [ ] MCP gateway cho intent context (Greptile step 4, Augment Context Engine MCP).
- [ ] Thorough/Precise review styles (Augment P/R dial).
- [x] Risk-scored PR triage + auto-approve low-risk — implemented (a9699af): `auto_approve_enabled=false`, gates = zero P0/P1 + verifier-confirmed ≤ `auto_approve_max_severity` (P3) + not draft + repo allowlist + 1/repo/hr; risk fields vẫn conservative (`require_merge_recommendation=false`).
- [x] Logic-gap detection: PR description/issue promises vs implemented code — implemented opt-in (`algo/business_logic_review.py`, P4.1) nhưng PROVEN non-viable trên free tier (round-4, 90870fd); revisit với paid model (P2-1). Missing-test-for-critical-function detection chưa có.
- [ ] Steps-of-reproduction + exportable "prompt for AI agent" per finding (CodeAnt UX).
- [x] Follow-up reviews: re-check earlier findings on synchronize — implemented: `review_finding_state.py` reconcile RESOLVED/reopened + `delta_review_enabled` opt-in (971cd30) scope diff since last reviewed sha.
- [ ] Symbolic-engine verification of suggested fixes before posting (Snyk hybrid) — hallucination filter on remediation.
- [x] Accept/reject learning loop — `algo/repo_learnings.py` enabled (`learnings_enabled=true`, ec2c37e); còn đo acceptance-rate trên prod trước khi proven.
- [x] **Outdated Rate metric** (BitsAI-CR) — implemented (585440c): `OUTDATED_RATE` metric + `outdated_rate_footer_enabled` flag; join findings với post-merge commits còn thiếu (P1-7 backlog).
- [ ] **Deterministic rules + LLM hybrid** (Kuaishou 1,100+ rules + BadCase library; BitsAI RuleChecker): evidence hội tụ — pure-LLM review cap ~10% adoption ở scale công nghiệp. Ta đã có static_triage + severity.py — hướng này là mở rộng rules layer.
- [ ] **Mixture-of-Prompts + routing** (Huawei iCodeReviewer): prompt experts per issue-type, route chỉ relevant experts → cắt FP hallucination. F1 63.98%, 84% acceptance production.
- [ ] **Multi-role review** (Kuaishou Reviewer/Meta-Reviewer/Validator/Translator; Tencent multi-role CR agent): ablation shows validator helps CPI hurts KBI — cần study trước khi adopt.
- [ ] **AST code slicing "Left Flow"** (Kuaishou ICML'25): context extraction bằng AST slice thay naive diff-window — validated ~10x baselines.
- [ ] **Benchmark-as-reward-signal** (ContextCRBench → +61.98% self-evolving): closed-loop eval→improvement pipeline.
- [~] **AACR-Bench annotation recipe**: AI-assisted + human-expert-verified → 285% more latent-defect coverage vs raw PR comments — partial: corpus đã grow 14→24 cases (a9699af, JS/Go/TS/Py classes + clean traps); recipe đầy đủ + judge-vs-human agreement chưa làm (P1-5).
- [ ] Review trong proprietary/internal Git hosts (Tencent 工蜂, JD Coding) — pattern webhook→review agent, applicable nếu repo không public.

### Bổ sung từ audit cross-check (các mechanism sót lại)

- [x] **Repo graph / codebase semantic index** — core DONE ở P3: `algo/repo_knowledge.py` + `existence_check.py` + callee depth-2 + API ROUTE CONTEXT + `.gitnexus` fallback chain (4/4 Cubic classes trên PR#270). Còn lại: full graph/embeddings cho semantic service bugs.
- [ ] **Related/similar PR retrieval** (Graphite): gửi related PRs + related codebase sections vào review request — precedent-aware review.
- [ ] **Cross-repository context** (Copilot, preview): search related public repos cho dependents/docs.
- [x] **Structured reasoning JSON per finding** (Cubic) — REFUTED trên stack này (feat/reasoning @ 2a4d438): FP-CLEAN-01 false-positive 3/4 ON vs 0/4 OFF; P3.12 đã ship `**Why:**` + confidence per finding dưới dạng prose (không phải JSON schema).
- [ ] **Dual-model trivial-vs-complex triage** (CodeRabbit): cheap model classify diff trivial (docs/renames) → skip ~50% cost. Khác model_routing (size-based) — đây là content-based.
- [ ] **Semi-formal reasoning prompting** (arXiv 2603.01896): explicit premises + execution-path traces + formal conclusions — patch-equivalence 78%→88%.
- [ ] **Output discipline** (Coval): constrained read-only agent, findings chỉ trên changed lines, MAX 3 findings, "usually silent" posture — chống noise bằng kỷ luật output thay vì filter sau.
- [x] **Incremental/delta review** (Bito) — implemented (971cd30): `delta_review_enabled=false` opt-in, watermark `repo_memory/delta_state.json`, scope diff since last reviewed sha, fail-open full review.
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

### AtoZ overhaul rounds 1-7 (73299a2 → a9699af, 2026-12-04) — trạng thái

- [x] **Infra P0**: run store `algo/review_run_store.py` (`repo_memory/review_runs.jsonl` + `failure_alerts.json`), log rotation (`pr_agent/log/__init__.py`), eval gate nightly cron + `--check-baseline`, repeated-failure alerts (≥3 → 1 throttled notice).
- [x] **Product P0/P1**: delta review `delta_review_enabled=false`, thread resolve `resolve_fixed_review_threads=true`, repo instructions `repo_instructions_enabled=true`, settings write-path `POST /api/dashboard/settings` → `repo_memory/dashboard_overrides.toml`, PR inbox + `/api/dashboard/runs` + `/api/dashboard/analytics`, eval run button, auto-approve/status-check/outdated-footer/fix-commit fences (tất cả flag-gated, default off), corpus 15→24 + judge evidence-cap.
- [ ] **Pending decisions**:
  - [ ] **Baseline regen**: `evals/baseline.json` note yêu cầu `--update-baseline` sau reviewed real-pipeline run → sau đó quyết định nightly-eval gate trên hard corpus 24-case (hiện gate chạy `--dry-run` specs).
  - [ ] **P1-6 severity/confidence calibration** — UNBLOCKED (corpus 24 + severity.py P0-P3 + verifier kept-set); sweep per-category thresholds, fixed FP budget, no recall loss.
  - [ ] **P1-5 corpus/judge**: ≥25 cases + judge-vs-human agreement trên ≥10 labeled cases; arm metadata trong `evals/history`.
  - [ ] **Learnings acceptance-rate** trên prod (`learnings_enabled=true` đang live).
  - [ ] **Flag pilots**: `delta_review_enabled`, `auto_approve_enabled`, `review_status_check_enabled`, `outdated_rate_footer_enabled`, `fix_commit_enabled` — bật per-repo sau smoke; `static_triage_enabled` vẫn chờ bandit/ruff systemd smoke (T8).
  - [ ] **P1-9 VI polish**: verify `response_language=vi` end-to-end + VI judge calibration.
  - [x] **README sync**: `num_max_findings` thực tế = 3, README.md:252 đã ghi đúng (stale note "README.md:223 vẫn ghi 6" đã hết hiệu lực).
- [ ] **P2 backlog** (chi tiết `research/atoz-feature-backlog.md`): P2-1 business pass re-enable (cần paid model), P2-2 agentic pull-context verifier, P2-5 marketplace listing, P2-6 global concurrency cap, P2-7 restart-resume, P2-10 ticket-aware validation; deferred: P2-3 TREX, P2-4 multi-role, P2-8 pre-PR tier, P2-9 cross-repo.

---

## Token-perf branch (feat/token-perf-opt) — verification backlog

- [x] **Eval smoke trên VPS** — 4/4 PASS, recall 1.0, FP=0, judge 5.0 [measured]. Worktree `/tmp/airev-eval` đã dọn (kèm secrets copy).
- [ ] **Console-wide sub-12px text sweep** — ~90 chỗ font 9.5–11.9px (stats.js inline styles, reviews.css, app.css `.bar-x` 9.5px, settings.css 9px...). Audit chỉ flag login.html; phần còn lại là dense ops aesthetic — quyết định design-system, cân nhắc floor 11px cho functional labels.
- [ ] **`?patches=summary` frontend wiring** — param đã có, chưa có caller (detail view cần patch text).
- [x] **`evals/.judge_cache.json` gitignore** — đã thêm.
- [ ] **Merge/deploy decision** — sau eval smoke pass.

---

## Phase 3 backlog (research round 2 — pending approval to execute)

- [x] **A1** `model_weak` — **SKIPPED per prior empirical evidence**: `.secrets.toml:12-14` records a previous A/B that showed no FP reduction + 2-4min added latency on free tier → reverted. Do not retry without new evidence.
- [x] **A2** `model_routing` — ENABLED on VPS `settings_prod/.secrets.toml` + local `settings_prod/.secrets.toml`: rule `{max_hunks=8, max_files=5} -> openai/openrouter/nvidia/nemotron-3.5-super-vl:free` (mid-tier model from the live fallback chain; small PRs skip ultra-550b primary). Verified via `get_settings(use_context=False)` on VPS: enable=True, rule parsed, prod chain intact.
- [x] **A3** fallback_models trim 7->4 — done local + VPS root .secrets.toml; settings_prod chain (different, already 6) untouched.
- [x] **A4** async file I/O — record_review_run_async via to_thread; output_sinks already off-loop via push_outputs_async (no change needed).
- [x] **A5** parallel repo-context fetches — ThreadPoolExecutor(8), order/error semantics preserved.
- [x] **B1** tiny_pr_hunks_threshold=5 set on VPS `settings_prod/.secrets.toml` `[pr_reviewer]` + local `settings_prod/.secrets.toml` — diffs with <5 hunks skip the verifier LLM pass. A/B on smoke already passed (4/4, recall 1.0, judge 5.0).
- [x] **B2** Field() descriptions condensed ~40-50% — smoke A/B 4/4 PASS recall 1.0 judge 5.0 [measured eval-20261209-131229].
- [x] **B3** repo_context_max_lines=300, skills.max_skills_tokens=4000 shipped defaults; secrets overrides (10000) still win locally — eval unaffected.
- [x] **B4** pr_reviewer.include_line_numbers config (default true); cross-tool rollout to pr_add_docs/pr_code_suggestions deferred.
- [x] **B5** enable_pr_diagram=false shipped; auto-describe already gated by GITHUB_ACTION.AUTO_DESCRIBE.
- [x] **C1** judge usage: honest chars/4 estimate fallback flagged estimated:true when gateway omits usage.
- [x] **C2** per-stage token breakdown shipped: `stage_scope` ContextVar in run_details.py; stages `review`/`verify`/`business_logic` labeled in pr_reviewer.py; `stage_tokens` emitted in structured_data (evals `_extract_stage_tokens` picks it up) + persisted as optional top-level key in review_runs.jsonl. Default bucket `"other"`. 11 new tests, suite 1119 passed.
- [x] **C3** compare.py delta_tokens_pct/delta_cost_pct/delta_pass_rate columns added.

### Phase 2 leftovers — RESOLVED

- [x] Console font sweep — done (floor 11px data / 12px prose, zero <11px remains)
- [x] `?patches=summary` wiring — done (diff.js lazy-loads full patch on expand)
- [x] Merge/deploy — done (main @ 5f8672f, VPS live, 1058 tests green on VPS)
