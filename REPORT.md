# AI-Review — Báo cáo tổng quan repo

> Tổng hợp từ 6 explore agents (read-only), ngày 2026-12-08. Không đọc các file secrets (`.secrets.toml`, `private-key.pem`).

---

## 1. Sản phẩm là gì

**AI-Review / Shino AI Review** — fork tùy biến nặng của Qodo PR-Agent: bot review PR tự động, chạy như FastAPI service local, review bằng LLM qua gateway 9Router (free-tier models).

Đặc trưng cốt lõi so với upstream:

- **Pipeline review nhiều lớp**: diff redaction → LLM review → finding verifier (LLM pass 2 bác bỏ findings) → static triage (linters) → severity P0–P3 → fuzzy dedup → publish inline + persistent comment + commit status.
- **Rust native core** (`native_rust/` → `libshino_native.so`): `shino_score_file`, `shino_estimate_tokens`, `shino_repair_yaml`, `shino_extract_defs`, `shino_filter_findings`, `shino_circuit_check/report` — load qua ctypes, fallback Python thuần (`pr_agent/algo/rust_accel.py`).
- **Persistence layer**: `repo_memory/` chứa `review_runs.jsonl`, `feedback.jsonl`, circuit state, pause state, learnings — powers dashboard + skip-unchanged fingerprint + delta review.
- **Ops dashboard**: SPA vanilla JS tại `/dashboard` (7 tabs: Now/Reviews/Stats/Eval/Benchmark/Stream/Settings), i18n EN/VI ~290 keys.
- **Skill injection**: `skills/shino-review`, `architecture-standards`, `security-hardening` — nạp vào prompt làm organizational standards.

---

## 2. Kiến trúc & entry points

```
Webhook (github_app.py :3000) ─┐
CLI (pr_agent/cli.py)          ├─→ PRAgent.handle_request → request_policy → tool.run()
Gateway (bin/ai-review-gateway /retrigger) ─┘
Mosaico A2A server (pr_agent/mosaico/) — JSONRPC + Bearer auth, nhận PR URL/diff dạng text
```

- **PRReviewer.run()** (`pr_agent/tools/pr_reviewer.py`) — pipeline chính:
  1. Skip-unchanged fingerprint (`review_fingerprint`)
  2. Fetch diff + token budget (`AttemptTokenBudget`)
  3. LLM call(s) — chunked nếu diff lớn (`review_merge.py`)
  4. Post-passes: business_logic (opt-in, OFF), finding_verifier, static_triage, existence_check
  5. Reconcile finding state (`review_finding_state.py` — ACTIVE/RESOLVED)
  6. Publish: inline comments, persistent comment, check-run, commit status, labels
  7. Telemetry → `review_runs.jsonl`
- **10 git providers**: GitHub, GitLab, Bitbucket (cloud + server), Azure DevOps, Gitea, Gerrit, CodeCommit, local git, plain diff.
- **Servers**: github_app (chính), gitlab/bitbucket/azure/gitea/gerrit webhooks, lambda variants, polling, github_action_runner, dashboard, ops_panel, review_upgrade.
- **Commands**: review, describe, improve, ask, ask_line, update_changelog, config, help, feedback (tiếng Việt), similar_issue, add_docs, generate_labels. (`help_docs` đang bị disable.)

### Module `algo/` theo nhóm

| Nhóm | Modules |
|---|---|
| LLM abstraction | `ai_handlers/` — litellm (primary, 3,732 dòng), openai + langchain (cold path), `cloud_auth.py` (1,912 dòng) |
| Diff/context | `diff_redaction`, `git_patch_processing`, `chunk_context`, `crossfile_context`, `repo_context`, `repo_knowledge`, `file_filter`, `language_handler` |
| Verify/dedup/quality | `finding_verifier` (987 dòng), `fuzzy_dedup`, `inline_comment_dedup`, `severity`, `static_triage` (1,039 dòng), `business_logic_review` |
| Persistence/state | `review_run_store`, `repo_learnings`, `repo_memory`, `feedback_store`, `review_finding_state`, `review_fingerprint`, `circuit_state`, `pr_pause_state` |
| Output | `output_models`, `output_sinks`, `review_json_output`, `artifacts`, `label_suggester` |
| Token/model | `token_budget`, `token_handler`, `model_routing` |

### Mosaico

A2A 1.0 server (`pr_agent/mosaico/`): JSONRPC endpoint + agent card + `/health`, Bearer auth, text router nhận PR URL/diff/free-text, SSRF-guarded diff fetch (HTTPS-only, public IP, ≤4MB, 20s timeout). In-memory task store.

---

## 3. Hệ thống eval & test

- **`evals/runner.py`** — real-pipeline eval qua plain-diff provider + LLM judge (9Router).
  - Metrics: `recall_rate` (ngưỡng 0.90), `average_judge_score` (≥3.8), `false_positives` (=0), `total_p1`.
  - Baseline gate `--check-baseline` với tolerance; `--update-baseline` sau nâng cấp có chủ đích.
  - Default corpus 4 cases: recall 1.0, score ~4.8. Hard corpus 31 cases: recall 0.75, score 3.71 — **signal-only, không gate** (free-tier variance).
- **`evals/case_runner.py` + `harness_eval.js` + `evals/specs/`** — structural spec engine kiểm tra config invariants + wiring (redaction, fuzzy_dedup, finding_verifier, review_state, review_upgrade...).
- **`evals/alert.py`** — tạo GitHub issue khi vi phạm ngưỡng chất lượng (token: App JWT → PAT → .secrets.toml → gh CLI).
- **`evals/judge.py`** — LLM judge với anti-ceiling guard (PASS ≥4.5 thiếu evidence bị cap 4.0), rubric: P1 miss → FAIL, clean-case FP → FAIL.
- **40 test files pytest** — coverage tốt: run store, outcome, confidence thresholds, parity features (BugBot/Qodo/CodeRabbit), GitHub app integration, delta review, dashboard i18n. Thiếu: integration test end-to-end với LLM thật, verifier agentic loop, multi-hop callee, reasoning field, auto-approve policy.
- **CI**: `ci.yml` (ruff E9/F + pytest), `deploy.yml` (self-hosted `ai-review` runner → `deploy/deploy.sh`), `eval.yml` (nightly cron + hard corpus signal-only).

---

## 4. Trạng thái dự án (PLAN.md / research/)

Triết lý **proof-gated**: mọi nâng cấp phải qua A/B eval mới bật.

- **Đã merge**: eval infra, run store, dashboard, delta review, thread resolution, repo learnings, repo knowledge index (`.gitnexus` fallback), existence check, crossfile context (opt-in), auto-approve, commit status, outdated-rate footer.
- **REFUTED**: multi-pass ensemble (không tăng recall, chậm 2.3x), dimension-specialized review (regression EC-ROUTER-01), structured reasoning JSON (Cubic-style).
- **PROVEN nhưng chưa bật / giới hạn free-tier**: model routing theo diff size, crossfile context, business-logic pass (timeout trên free models).
- **Backlog (Todo.md)**: TREX runtime validation, symbolic fix verification, recursive summarization across pushes, risk-tier routing, steps-of-reproduction + exportable agent prompt, ticket-aware validation (Jira AC), benchmark-as-reward loop, AACR-Bench, AST code slicing "Left Flow", deterministic rules + LLM hybrid (1,100+ rules), mixture-of-prompts, multi-role review.

### Nghiên cứu đối thủ (research/)

- **BugBot (Cursor)**: adopt resolution-rate metric, oncePerPr, size cap, linguist-generated exclusion, FP-flag command. Reject autofix agents, Temporal, cross-repo.
- **Cubic 2.0**: adopt reasoning+confidence schema, context-file ingestion, ROUTE CONTEXT. Deferred: multi-hop callee, agentic verify pass, micro-agents, UI verification.
- **Greptile**: adopt merge-readiness score, permuted-diff multi-pass + majority vote, cross-file context, embedding-similarity suppression, TREX (deferred — infra cost).
- **CodeRabbit**: adopt /pause /ignore /resume, /review full, /resolve, path_filters, path_instructions, learnings (@remember), rate-limit status.
- **Qodo v2**: adopt resolved-findings rendering, merge-readiness, risk fields (off by default).

---

## 5. Vấn đề & điểm yếu

### 5.1 Độ phức tạp tích lũy

| Mức | Vấn đề | Bằng chứng |
|---|---|---|
| Cao | `litellm_ai_handler.py` (3,732 dòng) + `cloud_auth.py` (1,912 dòng) — monolith | `[inferred]` từ file sizes |
| Cao | ~1,100 lint violations tồn tại sẵn; CI chỉ chạy ruff E9/F (syntax + pyflakes) | `[measured]` ci.yml scope |
| Cao | Config surface 900 dòng + 3 lớp override (global `.pr_agent.toml` / repo `.shino-review.json` / dashboard overrides) — không có config validation tool | `[inferred]` |
| Trung | Feature flags `SHINO_*` rải rác (STATIC_TRIAGE, BUSINESS_LOGIC_PASS, CROSSFILE_CONTEXT, PREEXISTING_TIER, VERIFIER_MODE...) | `[inferred]` |
| Trung | Dual Rust/Python implementation mọi hàm native → maintain kép | `[inferred]` rust_accel.py |
| Thấp | Magic numbers rải rác: fuzzy threshold 0.63, line tolerance 40, min shared tokens 4, circuit cooldowns — không central constants | `[inferred]` |

### 5.2 Feature flags / dead code

- `static_triage_enabled=false` (opt-in) nhưng module đã wire vào `_apply_static_triage`.
- `business_logic_pass_enabled=false` — PROVEN non-viable trên free tier (timeout).
- `model_routing` — mechanism hoạt động nhưng benefit chưa chứng minh (all free-tier).
- `delta_review_enabled=false`, `auto_approve_enabled=false`, `review_status_check_enabled=false`, `ac_traceability_enabled=false`, `fix_commit_enabled=false`, `outdated_rate_footer_enabled=false` — đã implement, đang tắt.
- Dead code: `openai_ai_handler.py` + `langchain_ai_handler.py` (cold path, không setting nào chọn), `help_docs` command bị disable (clone-target validation issue), deprecated `commitable_code_suggestions` spelling.
- `pr_agent/servers/review_upgrade.py` — module "review intelligence upgrade" với prompts đa ngôn ngữ; cần verify còn được gọi trong pipeline chính không.

### 5.3 Deploy & vận hành

- **Không rollback**: `deploy/deploy.sh` chỉ `git pull` main mới nhất.
- **Không HA**: single systemd process trong chroot `/opt/devbox`, `Restart=always`.
- **Drain timeout**: `DRAIN_TIMEOUT=600s` có thể thiếu cho review LLM dài; fallback SIGKILL.
- **Health check phụ thuộc dashboard**: `/api/dashboard/overview` chậm → deploy báo fail dù service khỏe.
- **`bin/ai-review-gateway`**: compiled binary, không có docs trong repo.
- **`scripts/setup_log_tab.sh`**: phụ thuộc herdr CLI + workspace ID `wC` hardcoded — không automated.
- **Chroot dependency**: systemd unit giả định `/opt/devbox` tồn tại.

### 5.4 Marketplace readiness — NOT READY

Theo `docs/marketplace-readiness.md`:
- P0 blockers: privacy policy URL (drafted, chưa host), per-installation data isolation, support contact/docs URL, listing assets.
- Single-tenant assumptions hardcoded: `/retrigger` unauthenticated, shared `repo_memory/` root, installation_id handling chưa đúng.
- LLM data-sharing disclosure bắt buộc (OpenRouter `:free` providers có thể log prompts).

### 5.5 Eval gaps

- Hard corpus (31 cases) recall 0.75 — signal-only, không gate → regression có thể bị che.
- `REPOCTX-01` timeout 480s trong hard corpus → không thực sự được eval.
- `dimension_cases.json`, `extra_cases.json` (PY-PREEXISTING) không nằm trong default/hard corpus.
- Không có eval cases cho: business_logic pass, repo learnings, static triage, model routing, reasoning field, agentic verify, multi-hop callee.

### 5.6 Security observations (không đọc secrets)

- Điểm mạnh: HMAC webhook verify, request body limit, SSRF guard (mosaico), secret redaction đa lớp (regex cho PEM/JWT/connection strings/provider tokens), `custom_merge_loader` chặn includes/preloads, `repo_memory` fail-closed containment, `secrets.compare_digest`, CLI argv-list (không shell string), Jira URL validation.
- Lưu ý: Gerrit provider dùng SSH password trong URL (dựa vào redaction); circuit state file không integrity check; per-directory settings có thể bị lạm dụng trên public repo (đã giới hạn non-critical sections); regex redaction chỉ cover known patterns — novel secret formats có thể lọt.

---

## 6. Nhận định tổng thể

`[inferred]` Fork này trưởng thành về kỹ sư: pipeline phòng thủ nhiều lớp, persistence có cấu trúc, eval-driven development thật (60+ eval history, baseline gate), kỷ luật "không bật feature chưa chứng minh" (nhiều hướng tiếp cận đã bị REFUTED bằng thực nghiệm). Rủi ro chính không nằm ở chất lượng review mà ở:

1. **Độ phức tạp tích lũy** — config 900 dòng + nhiều lớp override + feature flags + dual Rust/Python.
2. **Khoảng cách tới production/marketplace** — single-tenant, deploy đơn giản, secrets/docs chưa hoàn thiện.
3. **Free-tier ceiling** — nhiều feature PROVEN bị tắt vì model free timeout; recall hard corpus chỉ 0.75.

---

## Phụ lục: cấu trúc thư mục chính

```
pr_agent/          # core package
  agent/           # PRAgent dispatch + request policy
  tools/           # 14 tool commands (reviewer, description, questions...)
  algo/            # ~50 modules: pipeline, verify, dedup, state, routing
  algo/ai_handlers/# litellm/openai/langchain + cloud_auth
  git_providers/   # 10 providers
  servers/         # webhooks, github_app, dashboard, ops_panel, review_upgrade
  mosaico/         # A2A server
  telemetry/       # OTel + Prometheus
evals/             # runner, judge, specs, corpus, history (60+ runs)
tests/             # 40 pytest files
web/               # dashboard SPA (vanilla JS)
deploy/            # systemd unit, nginx conf, deploy.sh
docs/              # architecture, marketplace, upgrade notes
research/          # competitor research + candidates
skills/            # shino-review, architecture-standards, security-hardening
native_rust/       # Rust accel → libshino_native.so
repo_memory/       # runtime state (gitignored?)
scratch/, tmp/     # scratch work
```
