# PLAN.md — AI-Review Upgrade Plan (proof-gated)

Branch: `research/review-upgrade-plan`
Rule: chỉ items **PROVEN** bằng A/B trên eval corpus / real diff mới được ghi vào đây.
INCONCLUSIVE/REFUTED → xem `Todo.md`.

Baseline (evalfix, commit `12f43fa`): structural 9/9 suites PASS (50/50 checks), judged pipeline 6/6 (P=R=F1=1.0), `evals/runner.py` corpus 4/4 — P1 recall 3/3, FP=0, judge 5.0.

---

## P0 — Đã merge, cần bật dần trên prod

### 1. Eval infrastructure repair — PROVEN
- 3 spec files thiếu đã tạo (`ai-review-structure-{verifier,review-state,review-upgrade}.json`), `evals/judge.py` hardcoded key → đọc từ `.secrets.toml`, `harness_eval.js` worktree-aware (`AI_REVIEW_ROOT`).
- Evidence: 50/50 structural checks PASS; corpus baseline đo được.
- Action còn lại: chạy eval định kỳ trên corpus mở rộng (xem Todo T1).

### 2. Static-triage corroboration — PROVEN (opt-in, default OFF)
- Wire `static_triage.py` (trước là dead code ~900 dòng) vào `_prepare_pr_review` sau verifier: linter findings annotate `static_triage_corroboration` lên LLM findings khớp nhau. Không drop/reorder, fail-open.
- Fixes bắt buộc kèm theo (module unusable as-is): path-remap bug, schema mismatch (`relevant_file`/`issue_content`/`end_line`), interval line matching.
- Evidence: real diff (command injection + eval + NameError) → 2/3 findings corroborated (bandit/B602, ruff/F821), <1s, 0 crash; `tests/static_triage_wiring_test.py` 6/6 pass.
- Config: `[pr_reviewer].static_triage_enabled=true` hoặc `SHINO_STATIC_TRIAGE=1`. `ruff`+`bandit` đã cài vào `/opt/devbox/opt/AI-Review/venv` (shared với prod service); eslint/semgrep chưa có.
- **Rollout risk cần verify trước khi bật**: `static_triage._detect_tools` dùng `shutil.which` — service chạy qua systemd có thể không có `venv/bin` trong PATH → kiểm tra `which bandit ruff` trong service context, nếu thiếu thì thêm PATH hoặc cấu hình tool path.
- Rollout: bật trên 1 repo pilot, đo tỉ lệ corroboration/tuần trước khi mở rộng.

### 3. Risk-level schema fields — PROVEN populate; ⚠️ flags đang ON trong `.secrets.toml` (commit e17ea2e)
- `risk_level`, `merge_recommendation`, `failure_modes` populate đúng; render block bỏ qua gracefully.
- **Caveat lớn**: commit quickwins đã set `require_risk_assessment/require_merge_recommendation/require_failure_modes = true` trong `.secrets.toml` → `require_merge_recommendation` kích hoạt CI gate `_ci_gate_review_signals` (cli.py:251-280). **Chưa proof gate không false-positive block.**
- **Quyết định cần trước merge**: giữ gate ON (chấp nhận reviews có thể block CI) hay set `require_merge_recommendation=false` giữ fields ở chế độ informational.
- Evidence: 6 corpus cases chạy OK, fields xuất hiện trong JSON output.

### 4. Model primary: nemotron-3-ultra-550b — equal-quality trên corpus bão hòa, ~31% nhanh hơn
- A/B 3 models trên 6-case corpus: deepseek-v4.1-flash / nemotron-3-ultra / ernie-5.5-flash đều recall 3/3, FP=0, judge 4.9; wall time 520s→356s (ultra) / 282s (ernie — nhanh nhất nhưng là preview/flash model).
- **Caveat**: corpus ceiling → "equal" nghĩa là không đo được recall delta; claim chắc chỉ là tốc độ + stability. Cần corpus T1 để so sánh chất lượng thật.
- Action: đổi `model` primary → `openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`; **gỡ `google/gemma-4-31b-it:free` khỏi fallbacks** (persistent upstream 429 — mọi case fail).
- Pin model per-run: `CONFIG__MODEL`, `CONFIG__MODEL_WEAK`, `CONFIG__FALLBACK_MODELS='[]'` env overrides hoạt động (không cần sửa secrets).
- **Prod impact**: đổi primary có hiệu lực ngay khi merge branch vào main — cần approve riêng.

---

## P1 — Mechanism verified, chưa bật (config-gated sẵn)

### 5. Model routing by diff size — mechanism PROVEN, benefit UNPROVEN
- `model_routing.py route_primary_model` hoạt động thật (verify live: 1-hunk→cheap, 18-hunk→primary), được prepend vào `effective_chain` tại pr_processing.py:891-905.
- Hiện `enable=false, rules=[]`. Bật chỉ cần config rules — nhưng chưa có effort-tier concept và chưa chứng minh benefit (mọi model đều free-tier).
- Giữ disabled cho tới khi có model trả phí / cost data.

---

## P2 — Research-backed, CHƯA proof → backlog (xem Todo.md)

Từ research (Greptile/Cubic/Qodo/Anthropic/Meta/Google/Baz...), các hướng có evidence bên ngoài nhưng chưa test trên hệ thống mình:
- Multi-pass ensemble + permuted ordering (SWR-Bench +43% F1 claim) — INCONCLUSIVE ở đây.
- Dimension-specialized review (business-logic/UI-UX/perf) — INCONCLUSIVE.
- Cross-file caller context cho verifier — INCONCLUSIVE (weak-model risk).
- Diff-only reflector verifier (AACR-Bench style) — REFUTED trên weak model.
- TREX-style runtime validation (Baz/Greptile) — chưa thử.
- Recursive summarization cho large PRs (CodeRabbit) — chưa thử.
- Risk-tier routing trước deep review (Meta RADAR funnel) — chưa thử.
- Per-finding confidence + "pre-existing issue" severity tier (Anthropic purple / Cubic confidence field).
- Learnings/memories loop (Semgrep Memories, CodeRabbit learnings, Augment learning loop).
- Two review styles Thorough/Precise (Augment) — precision/recall dial.
- Diff restructuring (Devin Review: regroup edits by logic, dedup moves) — rẻ, đáng thử.

---

## Proof branches chưa merge (tham khảo, không vào plan tới khi retest)

| Branch | Commit | Trạng thái |
|---|---|---|
| `proof/ensemble` | 9e874f7 | INCONCLUSIVE — chờ corpus T1 + fuzzy dedup fix |
| `proof/dimensions` | bac9e6c | INCONCLUSIVE — chờ corpus T1 |
| `proof/verifier` | 13db7c4 | REFUTED trên weak model — opt-in off |
| `proof/crossfile` | 974cb6b | INCONCLUSIVE — cần verifier-model gate |
| `proof/models` | fc662b4 | Chỉ artifacts eval — recommendation đã vào P0.4 |
