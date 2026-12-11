# R1 — Refactor tách 10 file lớn (survey + phản biện hoàn tất 2026-12-11; R1.3 + R1.2 đã thực thi 2026-12-11)

Nguồn: 10 worker survey song song (model Sonnet) + 1 reviewer phản biện độc lập (refute-first).
Phương án chung được duyệt: **code-motion thuần túy** (move verbatim, không đổi logic), module gốc
làm aggregator + re-export; cụm có state dùng **mixin classes**, cụm pure dùng **module functions**.
Baseline chứng minh: `python -m pytest tests/ -q` = 1290 passed (exit 0) [measured].

> **Invariant mới (user quyết định 2026-12-11): MỌI module/file MỚI tạo trong R1 phải ≤ 800 dòng.**
> Module mới nào vượt 800 phải chia tiếp ngay trong cùng task (xem R1.2b, R1.3b trong Todo.md).
> Các file > 800 dòng NGOÀI phạm vi R1 (18 file, ví dụ `cloud_auth.py` 1912, `algo/utils.py` 1747,
> `pr_processing.py` 1880, `git_provider.py` 1433...) ghi vào backlog **R2** ở cuối file này, xử lý sau.

## Invariant chung bắt buộc (từ phản biện — áp dụng cả 10 file)

> **Quy tắc namespace-lookup:** mọi symbol bị test `monkeypatch.setattr` trên namespace module gốc
> (`pr_reviewer`, `ga`, `dashboard`, `ec`, `rk`...) phải được code gọi qua đúng namespace đó tại
> call-time (lazy `import module_gốc as _ns; _ns.symbol()`), hoặc giữ nguyên thân trong module gốc.
> Re-export tĩnh KHÔNG cứu được patch (rebind trên aggregator = no-op âm thầm, test vẫn xanh).

> **Quy tắc state duy nhất:** state mutable module-level (dict/lock/sentinel: `_pr_review_locks`,
> `_QUEUED`, `_review_gate`, `_TTL_CACHE`, `_EVAL_JOBS`, các cache của provider...) phải định nghĩa
> đúng một chỗ, mọi module khác đọc qua module sở hữu — cấm rebind, cấm tạo dict cục bộ cùng tên.

## Bảng tổng hợp 10 file (chi tiết từng file xem mục bên dưới)

| # | File | Dòng | Rủi ro (sau phản biện) | Cấu trúc đích | Điều kiện chấp nhận tối thiểu |
|---|---|---:|---|---|---|
| 1 | `pr_agent/tools/pr_reviewer.py` | 4734 | HIGH | `tools/review/`: 7 pure modules + 4 mixin | Danh sách patch-target đầy đủ + invariant namespace-lookup |
| 2 | `pr_agent/algo/ai_handlers/litellm_ai_handler.py` | 3732 | MEDIUM | 3 mixin: `litellm_routing/aws/request.py` | Re-export 22 attr "asserted by tests" + 4 attr `cloud_auth._handler_attr` tra |
| 3 | `pr_agent/git_providers/github_provider.py` | 3197 | LOW-MED | `github_mixins/`: `_cache.py` + files/comments_publish/threads/repo_settings/meta | Re-export `_reset_shared_api_caches`, `REQUIRE_APP_DEPLOYMENT_ENV`, `IncompletePullRequestFilesError`; cấm dict cục bộ trong mixin |
| 4 | `pr_agent/servers/dashboard.py` | 3100 | HIGH | 7 module `dashboard_*.py` mỗi module có router riêng | Cập nhật 26 patch trong `dashboard_test.py`+`dashboard_llm_test.py` cùng change, hoặc không tách |
| 5 | `pr_agent/git_providers/gitlab_provider.py` | 2740 | MED (ít test) | `gitlab_mixins/`: `_shared.py` + gl_diffs/submodules/incremental/files/publish/suggestions/meta | Smoke import + registry `"gitlab"` giữ nguyên path/class; không có test chuyên biệt nên phải tự viết smoke |
| 6 | `pr_agent/tools/pr_code_suggestions.py` | 2507 | LOW-MED | `tools/suggestions/`: thresholds/validation/publishing/rendering/chunking | Re-export `_markdown_code_span` (pr_reviewer:113 import); gộp `_supports_*`+`_edit_comment_safely` vào publishing |
| 7 | `pr_agent/servers/github_app.py` | 2261 | HIGH | 7 module `github_app_*.py`; giữ router+entrypoints+dispatch+app assembly | State+sentinel một object duy nhất ở module gốc; handler bị patch giữ namespace `ga` |
| 8 | `pr_agent/git_providers/azuredevops_provider.py` | 1990 | MED (0 test) | `azuredevops_mixins/`: ado_shared/diff/incremental/publish/threads/identity/settings | Re-export `AZURE_AGENT_RESPONSE_MARKER` (webhook:27 import); tên class không đổi (dedup so `type().__name__`); kèm smoke test |
| 9 | `pr_agent/algo/existence_check.py` | 1982 | MED-HIGH | `existence_index_cache.py` + `existence_repo_index.py` + `existence_rules.py` + `existence_context_checks.py` | Chọn trước DI-vs-namespace cho `_index_cache_root`/`get_settings` (tránh circular); giữ API `apply_existence_check`/`resolve_repo_root` |
| 10 | `pr_agent/algo/repo_knowledge.py` | 1937 | MEDIUM | `repo_knowledge_backends.py` + `repo_knowledge_sections.py`, orchestrator giữ cache | Bảng re-export 9+1 symbol cho `verifier_repo_context`; identity `_FsBackend`; `rk.get_settings` patch phải còn hiệu lực |

## Chi tiết từng file (đã qua phản biện — xem Todo.md mục R1.x để biết các bước + lệnh verify)

### 1. pr_reviewer.py → `pr_agent/tools/review/`
- Pure modules: `status_helpers.py` (compute_outdated_rate, _review_failure_comment, _review_status_*), `findings_ranking.py` (severity rank, caps, merge-risk/effort labels), `commit_suggestions.py` (fence helpers), `ac_traceability.py`, `auto_approve_state.py` (file I/O), `prompt_context.py` (_shed_repo_context_section, _dir/_repo_instructions_block, _redact_prompt_text), `thread_matching.py`.
- Mixins: `VerificationMixin` (2426–3302), `ChunkedPredictionMixin` (3317–3792), `InlineCommentsMixin` (4335–4588), `ReviewStateMixin` (1700–2425).
- Giữ lại: `__init__/run/parse_incremental/__getattr__`, `_prepare_pr_review` (orchestrator), YAML schema (`repair_yaml_string` bắt buộc vì `business_logic_review.py:487` gọi `PRReviewer.repair_yaml_string`), publish plumbing, re-export block.
- Patch-target trên namespace `pr_reviewer` (bắt buộc namespace-lookup): `get_settings`, `get_logger`, `verify_findings`, `_finding_verification_enabled`, `collect_repo_knowledge`, `repo_review_config` (xem tests/run_details_test.py:145-153, repo_instructions_test.py:169, chunk_repo_context_once_test.py:204-206, coderabbit_round2_test.py, qodo_parity_batch2_test.py, review_status_outdated_rate_test.py).
- Public bắt buộc re-export: `PRReviewer`, `compute_outdated_rate` (pr_agent/agent/pr_agent.py:44 import).

### 2. litellm_ai_handler.py → 3 mixin trong `ai_handlers/`
- `litellm_routing.py` (model routing/normalize, ~450d), `litellm_aws.py` (AWS creds/IMDS, ~400d), `litellm_request.py` (provider params, OpenRouter/Claude controls, prompt-cache, ~350d).
- Giữ lại: `__init__`, chat_completion pipeline (`chat_completion/_chat_completion_with_retry/_get_completion/_acompletion/probe_completion`), message building, module constants (`PROVIDER_SETTING_PATHS` — token_handler.py:220 import, `MODEL_RETRIES`, `MIN_MAX_OUTPUT_TOKENS`, `_ANTHROPIC_CACHE_*`).
- Re-export bắt buộc: 22 attr có comment "module attribute asserted by tests" + 4 attr `cloud_auth._handler_attr` resolve động (`JSONProviderRegistry`, `AnthropicModelInfo`, `_get_model_info_helper`, `_load_vertex_default_adc`).

### 3. github_provider.py → `github_mixins/`
- `_cache.py` (duy nhất giữ 5 cache dict + `_shared_api_cache_lock` + helpers `_shared_cache_*` + `_reset_shared_api_caches` + `env_flag_enabled` + rate-limit helpers), `files.py`, `comments_publish.py` (gồm comment-read cache keys), `threads.py` (GraphQL), `repo_settings.py`, `meta.py` (URL/identity/labels/reactions).
- Giữ lại: class declaration + `__init__` + capability flags + `_get_github_client/_get_repo/_get_pr` + re-export.
- Test instance-patch (`provider._post_graphql = ...`) an toàn với mixin [verified].

### 4. dashboard.py → 7 module `dashboard_*.py`
- `dashboard_common.py` (state chung `_TTL_CACHE/_FILE_CACHE/_REPO_ROOT/_DASH_TTL` + `_ttl_*`, `_file_cached`, `_log_path`, `_read_json`, `_tail_lines`, `_memory_root`), `dashboard_core.py`, `dashboard_memory.py`, `dashboard_activity.py`, `dashboard_eval.py` (`_EVAL_JOBS`), `dashboard_runs.py` (runs/pr/analytics ~1100d), `dashboard_settings.py` (settings+llm gộp vì cùng config_utils), `dashboard_scan.py` (scan+wiki gộp vì cùng `_scan_root`).
- `dashboard.py` còn: `router` aggregator include các router con + re-export.
- Circular `dashboard`↔`github_app` giữ lazy import trong hàm [verified].

### 5. gitlab_provider.py → `gitlab_mixins/`
- `_shared.py` (exceptions public: `DiffNotFoundError`, `IncompleteGitLabDiffError`, `GitLabDiffNotReadyError` + module helpers + adapters), `gl_diffs.py`, `gl_submodules.py`, `gl_incremental.py` (gồm `_get_own_user_id` — dùng chéo 3 nhóm), `gl_files.py` (F+G+H), `gl_publish.py` (I+K), `gl_suggestions.py` (J ~500d), `gl_meta.py` (D+L+M).
- Giữ: class declaration + `__init__` + `_set_merge_request` + re-export exceptions. Registry `"gitlab"` path/class không đổi; `inline_comment_dedup` so `type().__name__ == "GitLabProvider"`.
- Không có test chuyên biệt → bắt buộc smoke test sau mỗi bước.

### 6. pr_code_suggestions.py → `tools/suggestions/`
- `thresholds.py` (settings + `_deprecated_spellings_warned` global), `validation.py`, `publishing.py` (kèm `_supports_*` + `_edit_comment_safely`), `rendering.py` (render_suggestions_markdown, `_markdown_code_span`, get_score_str), `chunking.py` (retry/recovery chain).
- Giữ: `__init__`, `run()`, orchestration glue. Thứ tự tách: rendering → validation → publishing → chunking.
- Re-export bắt buộc: `_markdown_code_span` (pr_reviewer.py:113), `PRCodeSuggestions` (pr_agent.py:35, github_action_runner.py:30).

### 7. github_app.py → 7 module `github_app_*.py`
- `github_app_concurrency.py` (state: `_pr_review_locks`, `_QUEUED`, `_review_gate`, `_completed_webhook_deliveries` + `_dispatch_coalesced`, `_review_execution_slot`), `github_app_learnings.py`, `github_app_commands.py`, `github_app_handlers.py`, `github_app_review_config.py`, `github_app_auto.py`, `github_app_retrigger.py` (`_installations_cache`).
- Giữ lại gốc: `router` (github_lambda_webhook.py:5 import), webhook entrypoints, dispatch (`handle_request`/`_dispatch_request`), app assembly, `setup_logger` + `build_number`, re-export block.
- Patch-target namespace `ga` (10 tên, xem tests/coderabbit_commands_test.py, github_app_autocommand_failure_test.py, delta_review_test.py, failure_alert_test.py...): phải namespace-lookup qua `_ga()`.
- `dashboard.py:149` đọc `github_app._pr_review_locks` tại call-time → state phải ở một object duy nhất, không rebind (nguy cơ race 2 review song song nếu sai).

### 8. azuredevops_provider.py → `azuredevops_mixins/`
- `ado_shared.py` (module helpers/adapters/constants + SDK try-import), `ado_diff.py`, `ado_incremental.py`, `ado_publish.py`, `ado_threads.py`, `ado_identity.py`, `ado_settings.py`.
- Giữ: class declaration + `__init__` + `set_pr` + client/auth + capability flags + re-export `AZURE_AGENT_RESPONSE_MARKER` (azuredevops_server_webhook.py:27).
- 0 test → bắt buộc smoke: `import azuredevops_provider` + assert symbol + registry load.

### 9. existence_check.py → 4 module
- `existence_index_cache.py` (disk cache TTL 6h + clone cache), `existence_repo_index.py` (`_RepoIndex`), `existence_rules.py` (pure regex/patch-parse/checks — không chạm get_settings/subprocess), `existence_context_checks.py` (P3.6).
- Giữ ở orchestrator: `apply_existence_check`, `resolve_repo_root`, `check_diff_references`, `verify_finding_claims`, `is_enabled`.
- Patch-target `ec`: `get_settings` (6 site), `_index_cache_root` (4 site) — chọn DI (truyền Path vào cache module) thay vì namespace-lookup để tránh circular [theo phản biện].

### 10. repo_knowledge.py → 2 module + orchestrator
- `repo_knowledge_backends.py` (constants, `is_enabled`, `_FsBackend`, `_make_api_backend`, `_local_repo_root`, path helpers), `repo_knowledge_sections.py` (regex tables, ref extraction, CALLEE/API ROUTE/PROJECT builders — pure, nhận backend).
- Orchestrator giữ: `collect_repo_knowledge`, `_project_context_cache` + cache fns, `_gitnexus_context`.
- Re-export 9+1 symbol cho `verifier_repo_context.py` (`_lang_for`, `_SKIP_DIRS`, `_SOURCE_EXTS`, `_class_candidates`, `_FsBackend`, `_local_repo_root`, `_make_api_backend`, `_is_source_path`, `_route_files` + `ENV_ROOT`) và `pr_reviewer.py:3095` (`_local_repo_root`).
- `rk.get_settings` patch (repo_knowledge_test.py:392,406,660) phải còn hiệu lực; `_FsBackend` patch class attr an toàn nếu cùng class object.

## Thứ tự thực thi đề xuất (toàn cục)
1. File 3 (github_provider) — rủi ro thấp nhất, có test dày → tạo pattern mixin chuẩn cho các provider khác.
2. File 6 (pr_code_suggestions) + file 2 (litellm) — ít test patch, rủi ro vừa.
3. File 10 (repo_knowledge) + file 9 (existence_check) — algo pure-ish, dễ kiểm soát.
4. File 1 (pr_reviewer) — HIGH nhưng là mục tiêu chính; cần chuẩn bị kỹ patch-target list.
5. File 7 (github_app) + file 4 (dashboard) — HIGH, để cuối khi pattern đã vững.
6. File 5 (gitlab) + file 8 (azuredevops) — song song với 3 theo cùng pattern provider.

Verify sau MỖI bước: `python -m pytest tests/ -q` phải ra 1290 passed + import smoke các module bị chạm.

## R2 — Backlog file > 800 dòng ngoài phạm vi R1 (quyết định user 2026-12-11, chưa lên lịch)

Đo bằng script walk `pr_agent/**/*.py`, ngưỡng > 800 dòng [measured 2026-12-11]:
`cloud_auth.py` 1912, `pr_processing.py` 1880, `algo/utils.py` 1747, `pr_description.py` 1591,
`servers/review_upgrade.py` 1576, `tools/ticket_pr_compliance_check.py` 1458, `git_providers/git_provider.py` 1433,
`git_providers/gitea_provider.py` 1412, `algo/finding_verifier.py` 1133, `algo/repo_review_config.py` 1086,
`algo/review_run_store.py` 1085, `algo/static_triage.py` 1039, `ai_handlers/litellm_helpers.py` 1025,
`git_providers/bitbucket_provider.py` 1007, `tools/pr_similar_issue.py` 968,
`git_providers/codecommit_provider.py` 905, `git_providers/utils.py` 860.
Quy tắc khi vào R2: cùng invariant như R1 (code-motion, ≤ 800d/module mới, namespace-lookup, single-state, 1290 passed).
