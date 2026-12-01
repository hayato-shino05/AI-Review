# Todo.md — Validation backlog (INCONCLUSIVE / REFUTED / unexplored)

Nguyên tắc: không promote lên PLAN.md cho tới khi có A/B proof trên corpus khó hơn.

## T1 — Corpus mở rộng (BLOCKER cho mọi recall claim)
- [ ] Corpus hiện tại bão hòa: P1 recall 3/3, judge 5.0 mọi model → không đo được delta.
- [ ] Cần 10-20 cases với bug KHÓ hơn: multi-file interactions, caller-breakage, business-logic spec violations, UI/UX seeds — baseline phải MISS ít nhất 1-2 P1 thì ensemble/dimension/crossfile mới đo được.
- [ ] Nguồn: bugfix commits thật trong /opt/devbox/opt/test-repos/* (lấy parent-of-fix diff làm "buggy PR"), hoặc Greptile benchmark protocol (50 real bug-fix PRs traced to introducing commits).
- [ ] Thêm metric "Outdated Rate" (ByteDance): tỉ lệ flagged lines bị dev sửa sau đó — noise proxy rẻ.

## T2 — Ensemble multi-pass (branch `proof/ensemble`, commit 9e874f7)
- [ ] INCONCLUSIVE: recall untestable (corpus ceiling); phát hiện noise growth — `merge_review_chunks._key_issue_identity` chỉ dedup exact (file,header,content), reworded duplicates sống sót → judge phạt hallucination (5.0→4.58).
- [ ] TODO trước khi retest: wire `fuzzy_dedup.findings_fuzzy_match` vào merge path; test trên multi-file/multi-hunk diff (permutation hiện degenerate trên single-file cases).
- [ ] Cost đã đo: ~2.5-3x LLM calls/review.

## T3 — Dimension review (branch `proof/dimensions`, commit bac9e6c)
- [ ] INCONCLUSIVE: 3 seeded cases (DIM-UI/BIZ/PERF từ EC-book) — detection delta ~0 vì baseline đã bắt spec-violation + N+1; FP delta 0; ON cải thiện severity calibration nhẹ.
- [ ] DIM-UI-01 FAIL cả 2 modes: reviewer không surface `wishlist.php` (markup) — chỉ report `wishlist.js`. **Điều tra coverage gap upstream** (diff prep hay file selection drop PHP/markup?).
- [ ] Retest khi có corpus T1 với UI/business-logic bugs baseline miss.

## T4 — Cross-file context (branch `proof/crossfile`, commit 974cb6b)
- [ ] INCONCLUSIVE→có điều kiện: strong model (deepseek) CONFIRMED caller-break 2/2 với evidence chính xác; weak model (nemotron-nano) REFUTED sai 3/4 runs (confabulated "callers were updated") — **false-negative risk**.
- [ ] Trước khi bật: gate theo verifier model strength, hoặc thêm rubric "verify each caller snippet" vào prompt. Module `crossfile_context.py` sẵn sàng (env `SHINO_CROSSFILE_CONTEXT=1`).

## T5 — Reflector verifier (branch `proof/verifier`, commit 13db7c4)
- [ ] REFUTED trên weak model: false-REFUTED seeded P1 (TOCTOU) với fabricated quote, conf 0.95-1.0, nondeterministic.
- [ ] Chỉ retry nếu `model_weak` được nâng cấp (model mạnh hơn) — falsification framing có thể đúng với model đủ mạnh. Giữ opt-in `SHINO_VERIFIER_MODE=reflector`, default off.

## T6 — Confidence threshold (quickwins Q2)
- [ ] INCONCLUSIVE: verifier confidences cluster 0.95-1.0 hoặc absent → sweep 0.3/0.4/0.5 flat. Giữ 0.4.
- [ ] Cần calibration data: log confidence distribution trên corpus lớn hơn; cân nhắc per-category thresholds (Uber uReview).

## T7 — Model sensitivity (branch `proof/models`)
- [ ] H1 inconclusive (corpus ceiling), H2 (model inversion ~10% cross-family recall) không test được — cần corpus T1 + author-family attribution.
- [ ] Action đã rõ: apply P0.4 (đổi primary + gỡ gemma-4-31b).

## T8 — Ops hygiene phát hiện trong proof
- [x] `evals/judge.py` hardcoded key → đã fix trong evalfix (merged).
- [ ] **Quyết định `.secrets.toml` flags** (commit e17ea2e): `require_merge_recommendation=true` kích hoạt CI gate `_ci_gate_review_signals` chưa được proof an toàn — giữ ON hay set false trước khi merge research branch vào main.
- [ ] `repo_memory/.circuit_state.json` bị eval runs modify → thêm vào .gitignore hoặc tách runtime state.
- [ ] `/opt/devbox/tmp/test_finding_verifier.py` hardcode path `/opt/devbox/opt/AI-Review` → sửa dùng worktree-relative.
- [ ] Pre-existing bug: `format_and_publish_benchmark_review` lỗi `'PullRequestMimic' object has no attribute 'body'` trên plain-diff path (xảy ra cả khi flags off).
- [ ] Verifier nondeterminism: cùng finding REFUTED ở run này, kept ở run khác — cân nhắc verify 2 lần / majority vote cho findings quan trọng (liên quan ensemble learnings).
- [ ] Dọn 8 worktrees `/opt/devbox/opt/AI-Review-wt/*` + `tmp/proof/` artifacts sau khi retest xong; giữ lại các branch `proof/*` làm reference.
- [ ] Upgrade `model_weak` (hiện nemotron-3-nano-omni free-tier): nhiều REFUTED-verdict đến từ verifier yếu — reflector (T5) và crossfile (T4) đều cần verifier mạnh hơn mới retest công bằng.
- [ ] Verify `bandit`/`ruff` resolve trong systemd service context trước khi bật `static_triage_enabled` (xem PLAN P0.2).

## T9 — Research backlog chưa explore (cần proof agent riêng)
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
