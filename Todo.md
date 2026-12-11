# Todo.md — Backlog thực thi (R1: tách 10 file lớn)

Nguồn: PLAN.md mục R1 (đã qua survey 10 worker + phản biện độc lập 2026-12-11).
Quy tắc thực thi mỗi task: code-motion thuần túy, không đổi logic; module gốc re-export;
state một object duy nhất; symbol bị test patch phải namespace-lookup qua module gốc.
**Mọi module mới phải ≤ 800 dòng** (user 2026-12-11) — file >800d ngoài R1 xem backlog R2 trong PLAN.md.
Verify sau MỖI bước: `python -m pytest tests/ -q` = 1290 passed + import smoke. Baseline hiện tại: 1290 passed [measured].

## R1.3 — github_provider.py → github_mixins/ (LOW-MED, làm đầu tiên để tạo pattern) — ✅ DONE 2026-12-11
- [x] B1: `github_mixins/_cache.py` (5 cache dict + lock + `_shared_cache_*` + `_reset_shared_api_caches` + `env_flag_enabled` + rate-limit helpers); re-export từ gốc (cùng object — đã kiểm identity). Verify: `pytest tests/github_provider_shared_cache_test.py -q` ✅
- [x] B2: `threads.py` (GraphQL, 11 method, 463d). Verify: `pytest tests/review_thread_resolution_test.py tests/fix_commit_suggestions_test.py -q` ✅
- [x] B3: `repo_settings.py` (19 method, 412d, gồm `get_languages`). Verify: shared_cache_test phần get_repo_settings ✅
- [x] B4: `meta.py` (43 method, 532d). Verify: `pytest tests/app_deployment_guard_test.py tests/delta_review_test.py tests/auto_approve_test.py -q` ✅
- [x] B5: `files.py` (20 method, 647d, gồm `_get_diff_files`). Verify: `pytest tests/github_provider_files_test.py -q` ✅
- [x] B6: `comments_publish.py` (36 method, 836d, gồm approve/auto_approve/is_pr_draft). Verify: full suite ✅
- [x] Re-export bắt buộc: `_reset_shared_api_caches`, `REQUIRE_APP_DEPLOYMENT_ENV`, `IncompletePullRequestFilesError` — đã assert bằng import smoke ✅
- Kết quả: `github_provider.py` 3197 → 292 dòng; MRO `GithubProvider(CacheMixin, ThreadsMixin, RepoSettingsMixin, MetaMixin, FilesMixin, CommentsPublishMixin, GitProvider)` [measured]; full suite `1290 passed` [measured]; registry `github` vẫn load đúng class [measured]; AST audit 141/141 method chuyển verbatim, không drift [measured by worker]. Ghi chú: `get_languages` ở `repo_settings.py`, approve ở `comments_publish.py` (lệch nhỏ so plan, không ảnh hưởng hành vi). **Đã commit ec0d918 + push + verify VPS (1288 passed/2 skipped, service restart OK)** [measured].
- [x] **R1.3b: chia nhỏ `github_mixins/comments_publish.py` (836d > 800)** — ✅ DONE 2026-12-11: tách thêm `check_runs_approve.py` (231d, `CheckRunsApproveMixin` 10 method: check-run publish/commit-status/approve/auto_approve); `comments_publish.py` còn 612d (26 method). MRO mới có `CheckRunsApproveMixin` [measured]. Verify: full `1290 passed` [measured], 8 file provider `157 passed` [measured], cache identity 6 object `is _cache` [measured], ruff clean [measured], mọi file trong package ≤ 800d [measured], AST audit 36→36 method không mất/trùng. Chưa commit.

## R1.6 — pr_code_suggestions.py → tools/suggestions/ (LOW-MED) — ✅ DONE 2026-12-11
- [x] B1: `rendering.py` (render_suggestions_markdown, get_score_str, `_markdown_code_span`, generate_summarized_suggestions)
- [x] B2: `validation.py` (parse/validate line range, `_truncate_if_needed`, `_validate_python_replacement_syntax`)
- [x] B3: `publishing.py` (publish_persistent_comment_with_history, `_edit_comment_safely`, `_supports_*`, push_inline_code_suggestions)
- [x] B4: `chunking.py` (retry/recovery chain)
- [x] B5: `thresholds.py` (settings + `_deprecated_spellings_warned`)
- [x] Re-export bắt buộc: `_markdown_code_span` (pr_reviewer.py:113), `PRCodeSuggestions`
- [x] Verify mỗi bước: `python -c "from pr_agent.tools.pr_code_suggestions import PRCodeSuggestions, _markdown_code_span"` + `pytest tests/ -q`

## R1.2 — litellm_ai_handler.py → 3 mixin (MEDIUM) — ✅ DONE 2026-12-11
- [x] B1: `litellm/litellm_routing.py` (`RoutingMixin`, 12 method, 224d) — verify `pytest tests/pr_agent_outcome_test.py tests/security_critical_test.py -q` ✅ (84 passed)
- [x] B2: `litellm/litellm_aws.py` (`AWSMixin`, 18 method, 406d, giữ `AWS_PROVIDER_CALL_FALLBACK_MESSAGE`)
- [x] B3: `litellm/litellm_request.py` (`RequestMixin`, 42 method, 1518d, giữ `PROVIDER_SETTING_PATHS` + cache constants)
- [x] Re-export bắt buộc: 22 attr "asserted by tests" + 4 attr cloud_auth._handler_attr (`JSONProviderRegistry`, `AnthropicModelInfo`, `_get_model_info_helper`, `_load_vertex_default_adc` — identity đã assert) + `PROVIDER_SETTING_PATHS` + 26 import side-effect names
- [x] Smoke: `import cloud_auth, litellm_ai_handler` assert các attr tồn tại trên module chính ✅ MRO `LiteLLMAIHandler(RoutingMixin, AWSMixin, RequestMixin, BaseAiHandler)` [measured]
- Kết quả: `litellm_ai_handler.py` 3732 → 1703 dòng; full suite `1290 passed` [measured]; AST audit 89/89 method không drift (1 đổi tên static-dispatch nội bộ `_estimate_cached_prefix_tokens`, cùng code object); `_ANTHROPIC_CACHE_WARNING_LOG` single-state [measured]; ruff E9,F clean [measured]. Chưa commit.
- [x] **R1.2b: chia nhỏ `litellm/litellm_request.py` (1518d > 800)** — ✅ DONE 2026-12-11: tách thêm `litellm_messages.py` (793d, `MessagesMixin` 30 method: message building/reasoning/token budgets/prompt-cache); `litellm_request.py` còn 747d (`RequestMixin(MessagesMixin)`, 12 method credential/transport). MRO: `LiteLLMAIHandler → RoutingMixin → AWSMixin → RequestMixin → MessagesMixin → BaseAiHandler` [measured]. Verify: full `1290 passed` [measured], 4 attr cloud_auth identity [measured], single-state constants [measured], ruff clean, ≤800d mọi file [measured], AST audit 42/42 method không mất/trùng. Chưa commit (sẽ gộp với R1.2+R1.3b).

## R1.10 — repo_knowledge.py → backends + sections (MEDIUM) — ✅ DONE 2026-12-11
- [x] B1: `repo_knowledge_backends.py` (constants, is_enabled, _FsBackend, _make_api_backend, _local_repo_root, path helpers) + re-export
- [x] B2: `repo_knowledge_sections.py` (regex, ref extraction, CALLEE/API ROUTE/PROJECT builders — pure, nhận backend)
- [x] Orchestrator giữ: `collect_repo_knowledge`, `_project_context_cache`, `_gitnexus_context`
- [x] Re-export 9+1 symbol cho verifier_repo_context + ENV_ROOT; `rk.get_settings` patch phải còn hiệu lực
- [x] Verify: `pytest tests/repo_knowledge_test.py tests/chunk_repo_context_once_test.py -q` + `python -c "from pr_agent.algo import verifier_repo_context"`

## R1.9 — existence_check.py → 4 module (MED-HIGH) — ✅ DONE 2026-12-11
- [x] B1: `existence_rules.py` (pure regex/patch/checks — KHÔNG chạm get_settings/subprocess)
- [x] B2: `existence_repo_index.py` (`_RepoIndex`)
- [x] B3: `existence_index_cache.py` (disk cache; nhận `root: Path` qua tham số — chọn DI thay vì namespace-lookup để tránh circular)
- [x] B4: `existence_context_checks.py` (P3.6)
- [x] Giữ ở orchestrator: `apply_existence_check`, `resolve_repo_root`, `check_diff_references`, `verify_finding_claims`
- [x] Patch-target `ec` cần xử lý: `get_settings` (6 site), `_index_cache_root` (4 site)
- [x] Verify: `pytest tests/existence_check_test.py tests/verifier_repo_context_test.py -q` + `python -c "import pr_agent.tools.pr_reviewer"`

## R1.1 — pr_reviewer.py → tools/review/ (HIGH — mục tiêu chính) — ✅ DONE 2026-12-11
- [x] Chuẩn bị: xuất danh sách patch-target đầy đủ (grep tests/ `monkeypatch.setattr(pr...)`): get_settings, get_logger, verify_findings, _finding_verification_enabled, collect_repo_knowledge, repo_review_config
- [x] B1: pure modules (status_helpers, findings_ranking, commit_suggestions, ac_traceability, auto_approve_state, prompt_context, thread_matching) + re-export
- [x] B2: `VerificationMixin` — các symbol bị patch phải gọi qua namespace `pr_reviewer` tại call-time
- [x] B3: `ChunkedPredictionMixin`
- [x] B4: `InlineCommentsMixin`
- [x] B5: `ReviewStateMixin` (rủi ro cao nhất, làm cuối)
- [x] Giữ lại: `__init__/run/_prepare_pr_review`/YAML schema/re-export block
- [x] Re-export bắt buộc: `PRReviewer`, `compute_outdated_rate` (pr_agent.py:44)
- [x] Verify mỗi bước: `pytest tests/ -q` + `python -c "from pr_agent.tools.pr_reviewer import PRReviewer, compute_outdated_rate"`

## R1.7 — github_app.py → 7 module github_app_* (HIGH) — ✅ DONE 2026-12-11
- [x] Chuẩn bị: bảng symbol → module sở hữu → ai patch (10 tên patch namespace `ga`)
- [x] Giữ ở gốc: router (github_lambda_webhook.py:5), webhook entrypoints, dispatch, app assembly, state (`_pr_review_locks`, `_QUEUED`, `_review_gate`, `_completed_webhook_deliveries`, `_installations_cache`) — MỘT object duy nhất, dashboard.py:149 đọc qua namespace gốc
- [x] B1: `github_app_concurrency.py` — verify `pytest tests/github_app_coalesced_test.py tests/github_app_review_concurrency_test.py -q`
- [x] B2: `github_app_review_config.py` — verify delta_review + qodo_parity_batch2 + repo_review_config_test
- [x] B3: `github_app_commands.py` — verify info_commands + coderabbit_commands
- [x] B4: `github_app_learnings.py` — verify repo_learnings_capture_test
- [x] B5: `github_app_auto.py` — verify autocommand_failure + coderabbit
- [x] B6: `github_app_retrigger.py`
- [x] B7: `github_app_handlers.py` (cuối, rủi ro cao nhất)
- [x] Handler bị patch phải gọi qua `_ga()` namespace-lookup

## R1.4 — dashboard.py → 10 module dashboard_* (HIGH) — ✅ DONE 2026-12-11
- [x] Điều kiện tiên quyết: cập nhật 26 monkeypatch trong `tests/dashboard_test.py` + `tests/dashboard_llm_test.py` cùng change (đổi target sang module sở hữu) — hoặc không tách
- [x] B1: `dashboard_common.py` (state chung `_TTL_CACHE/_FILE_CACHE/_REPO_ROOT/_DASH_TTL` + helpers) — một dict duy nhất
- [x] B2: `dashboard_scan.py` (scan+wiki, `_SCAN_CACHE`, `_wiki_payload_cache`) — verify `-k "scan or wiki"`
- [x] B3: `dashboard_eval.py` (`_EVAL_JOBS`) — verify `-k eval`
- [x] B4: `dashboard_settings.py` (settings+llm) — verify settings_override_test + `-k "settings or llm"`
- [x] B5: `dashboard_memory.py` + `dashboard_activity.py`
- [x] B6: `dashboard_runs.py` (~1100d) — verify toàn bộ dashboard_test
- [x] B7: `dashboard_core.py` (cuối)
- [x] Giữ lazy import github_app trong handler (circular)
- [x] Verify: `pytest tests/dashboard_test.py tests/dashboard_llm_test.py tests/dashboard_auth_test.py tests/settings_override_test.py -q` + full suite

## R1.5 — gitlab_provider.py → gitlab_mixins/ (MED) — ✅ DONE 2026-12-11
- [x] B1: `_shared.py` (exceptions public + helpers + adapters) + re-export
- [x] B2: `gl_submodules.py` → B3: `gl_diffs.py` → B4: `gl_incremental.py` (gồm `_get_own_user_id`) → B5: `gl_files.py` → B6: `gl_publish.py` → B7: `gl_suggestions.py` → B8: `gl_meta.py`
- [x] Giữ: class declaration + `__init__` + `_set_merge_request`; registry path/class không đổi
- [x] Bắt buộc smoke mỗi bước (không có test): `python -c "import pr_agent.git_providers.gitlab_provider as m; print(m.GitLabProvider.__mro__)"` + full suite

## R1.8 — azuredevops_provider.py → azuredevops_mixins/ (MED) — ✅ DONE 2026-12-11
- [x] B1: `ado_shared.py` → B2: `ado_threads.py` → B3: `ado_identity.py` → B4: `ado_diff.py` → B5: `ado_incremental.py` → B6: `ado_publish.py` → B7: `ado_settings.py`
- [x] Re-export bắt buộc: `AZURE_AGENT_RESPONSE_MARKER` (azuredevops_server_webhook.py:27), class name không đổi (dedup so `type().__name__`)
- [x] Smoke bắt buộc: import module + assert symbol + `from pr_agent.git_providers import get_git_provider_with_context`
