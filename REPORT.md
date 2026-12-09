# AI-Review — Báo cáo tổng quan repo

> Cập nhật 2026-12-09 sau 2 chương trình nâng cấp "AtoZ" (Graphite/Cubic/CodeRabbit parity) + dashboard overhaul + shared auth. Báo cáo trước: 2026-12-08. Không đọc các file secrets (`.secrets.toml`, `private-key.pem`).

---

## 1. Sản phẩm là gì

**AI-Review / Shino AI Review** — fork tùy biến nặng của Qodo PR-Agent: bot review PR tự động, chạy như FastAPI service, review bằng LLM qua gateway (9Router/CLIProxyAPI), kèm ops dashboard đầy đủ.

Đặc trưng cốt lõi so với upstream:

- **Pipeline review nhiều lớp**: diff redaction → repo knowledge/existence check → LLM review (chunked nếu diff lớn) → finding verifier (LLM pass 2) → static triage → severity P0–P3 → fuzzy dedup → addressed-detection → publish inline + persistent comment + commit status + labels.
- **Finding schema mở rộng** (Graphite parity): mỗi finding có `reasoning`, `confidence`, `reproduction` (steps), `fix_prompt` (prompt sẵn cho coding agent), `category` (bug/security/performance/style/…), `risk_level`, `failure_modes`, `merge_recommendation` — render inline `<details>` + summary markdown.
- **Rust native core** (`native_rust/` → `libshino_native.so`): score/token-estimate/yaml-repair/def-extract/findings-filter/circuit — load qua ctypes, fallback Python thuần (`pr_agent/algo/rust_accel.py`).
- **Persistence layer**: `repo_memory/` — `review_runs.jsonl`, `feedback.jsonl`, `learnings/*.jsonl` (human replies + 👍/👎 reactions), circuit/pause state, `wiki/*.json` (persisted wiki docs) — powers dashboard + skip-unchanged fingerprint + delta review.
- **Ops dashboard**: SPA vanilla JS tại `/dashboard` — `web/feature/<area>/` modules (core, overview, reviews, stats, eval, benchmark, wiki, scan, settings, stream, palette), i18n EN/VI ~290 keys, hash router (`#/reviews/<repo>/<pr>`, `#/wiki/<repo>`), ⌘K palette, SSE log stream.
- **Shared auth**: cookie-session login (HMAC, HttpOnly, 7 ngày) dùng chung cho dashboard + mọi service nginx-fronted; credential store là Apache htpasswd (`$apr1$` verify bằng pure-Python port của `apr_md5.c` — libxcrypt không hỗ trợ apr1).
- **Skill injection**: `skills/shino-review`, `architecture-standards`, `security-hardening`.

---

## 2. Kiến trúc & entry points

```
Webhook (github_app.py :3000) ─┐
CLI (pr_agent/cli.py)          ├─→ PRAgent.handle_request → request_policy → tool.run()
Gateway /retrigger ────────────┘        (RETRIGGER_TOKEN + repo allowlist)
Mosaico A2A server (pr_agent/mosaico/) — JSONRPC + Bearer, SSRF-guarded
nginx auth_request ─→ GET /auth/check   (share session cookie với /cliproxy/)
```

- **PRReviewer.run()** (`pr_agent/tools/pr_reviewer.py`, ~4,400 dòng) — pipeline chính:
  1. Skip-unchanged fingerprint (`review_fingerprint`)
  2. Coalesced dispatch (`_dispatch_coalesced` — N retriggers → ≤1 rerun + queued ack)
  3. Fetch diff + token budget (`AttemptTokenBudget`, shedding theo `_RK_SHED_ORDER`)
  4. Repo context: `collect_repo_knowledge` → `REPO KNOWLEDGE` block; `existence_check` inject P1 cho missing refs + re-verify claims; `verifier_repo_context` → `REPO EVIDENCE`
  5. LLM call(s) — chunked (`review_merge.py`), fallback chain, `customRules`/`exclusions` từ `.shino-review.json` inject dạng untrusted guidance
  6. Post-passes: `finding_verifier`, `static_triage` (opt-in), `business_logic_review` (opt-in, OFF mặc định — timeout free tier)
  7. Reconcile finding state (`review_finding_state.py` — ACTIVE/RESOLVED + **addressed detection**: dòng bị commit sau chạm vào → marked addressed)
  8. Comment routing: `inlineMinSeverity`/caps từ `.shino-review.json`, resolved "+N more" section, `<sub>Context:</sub>` footer, risk hints khi score < 4.0
  9. Publish: inline comments, persistent comment, check-run, commit status `ai-review/shino`, labels, thread auto-resolution
  10. Telemetry → `review_runs.jsonl`; learnings capture (human replies + reactions)
- **PR comment commands** (dispatch trong `github_app.py`, deterministic hoặc agent-routed):
  - Agent commands: `/review` (`full|deep|fast`), `/describe`, `/improve`, `/ask` (repo-grounded Q&A), `/ask_line`, `/tests` (unit-test suggestions), `/update_changelog`, `/similar_issue`, `/add_docs`, `/feedback`, `/help`
  - Local deterministic: `/checks` (CI failure summary, dedup per SHA), `/labels` (zero-LLM), `/pause` `/resume`, `/rate` `/rate-limit` `/limits` `/quota`, `/repo-config` `/configuration`, `/resolve`, `/remember`, `/fp`
  - Collaborator-gated cho state-changing; bot authors ignored; fail-open.
- **10 git providers**: GitHub, GitLab, Bitbucket (cloud + server), Azure DevOps, Gitea, Gerrit, CodeCommit, local git, plain diff.
- **Servers**: github_app (chính), gitlab/bitbucket/azure/gitea/gerrit webhooks, lambda variants, polling, github_action_runner, dashboard, ops_panel, review_upgrade, `dashboard_auth`.
- **Dashboard auth** (`dashboard_auth.py`): `DashboardAuthMiddleware` gate `/dashboard` + `/api/dashboard/*`; routes `/login`, `/auth/login|check|logout` (root-level, ngoài gated prefix); modes: htpasswd (`auth.htpasswd_path`/`AI_REVIEW_HTPASSWD`) > password (`dashboard.auth_password`/`AI_REVIEW_DASHBOARD_PASSWORD`) > open. Cookie HMAC secret derive từ credential material → rotate password = invalidate sessions.

### Module `algo/` theo nhóm (hiện ~55 modules)

| Nhóm | Modules |
|---|---|
| LLM abstraction | `ai_handlers/` — litellm (primary), openai + langchain (cold path), `cloud_auth.py` |
| Diff/context | `diff_redaction`, `git_patch_processing`, `chunk_context`, `crossfile_context`, `repo_context`, `repo_knowledge`, `verifier_repo_context`, `file_filter`, `language_handler`, `shino_context_enricher` |
| Verify/dedup/quality | `finding_verifier`, `fuzzy_dedup`, `inline_comment_dedup`, `severity`, `static_triage`, `business_logic_review`, `existence_check` |
| Persistence/state | `review_run_store`, `repo_learnings`, `repo_memory`, `feedback_store`, `review_finding_state`, `review_fingerprint`, `circuit_state`, `pr_pause_state`, `reaction_learnings`, `repo_review_config`, `run_details` |
| Output | `output_models`, `output_sinks`, `review_json_output`, `artifacts`, `label_suggester`, `comment_identity`, `prompt_fragments` |
| Token/model | `token_budget`, `token_handler`, `model_routing` |
| Misc | `ci_feedback`, `url_safety`, `setting_utils`, `cli_args`, `types`, `utils`, `rust_accel` |

### Dashboard API surface (`servers/dashboard.py`, ~2,900 dòng)

Reads: `/overview`, `/queue`, `/events` (SSE), `/circuits`, `/paused`, `/models`, `/memory`, `/activity`, `/eval`, `/benchmarks`, `/settings` + `/settings/schema`, `/runs`, `/pr`, `/analytics`, `/eval/jobs`, `/scan`, `/wiki`, `/llm`.
Writes (whitelist, non-secret): `POST /settings` (→ `repo_memory/dashboard_overrides.toml`, live-apply không cần restart), `POST /llm` (OpenAI-compatible key/base-url), `POST /eval/run`, `POST /wiki/generate` (→ `repo_memory/wiki/`).
Perf: file-backed reads memoized trên `(size, mtime)` + TTL cache; `_wiki_payload` TTL 60s.

### Web frontend (`web/`)

```
web/index.html, app.css, login.html
web/feature/core/       boot, i18n (~290 keys), util, router, chrome, events, keys, main, compare, charts.css
web/feature/overview/   overview.js
web/feature/reviews/    reviews, review-detail, diff, artifact + reviews.css
web/feature/stats/      stats.js + stats.css        (KPIs, deltas, SVG charts, acceptance panel)
web/feature/eval/       eval.js                     (ledger, tier pass rates, flaky, A/B)
web/feature/benchmark/  benchmark.js
web/feature/wiki/       wiki.js + wiki.css          (cards → #/wiki/<repo> reader: search, TOC, on-this-page rail)
web/feature/scan/       scan.js + scan.css          (static codebase scan: severity/rule filters, detail panel)
web/feature/settings/   settings.js + settings.css  (schema-driven tabs, toggles)
web/feature/stream/     stream.js + stream.css      (SSE log stream)
web/feature/palette/    palette.js + palette.css    (⌘K)
web/vendor/morphicons/  vendored icons
```

Routes: `#/overview`, `#/reviews` (+`#/reviews/<repo>/<pr>` detail), `#/stats`, `#/eval`, `#/benchmark`, `#/wiki` (+`#/wiki/<repo>`), `#/scan`, `#/logs`, `#/settings`. Keys: `g`+letter / `1`–`9` section jumps, `/` filter, `?` shortcut sheet.

---

## 3. Hệ thống eval & test

- **`evals/runner.py`** — real-pipeline eval qua plain-diff provider + LLM judge.
  - Metrics gate: `recall_rate` ≥0.90, `average_judge_score` ≥3.8, `false_positives` =0, `total_p1`.
  - **Corpus tiers** (mới): `tier: smoke|standard|hard` per case, `--tier` filter, `tier_stats` trong summary; `--model` override; per-case `cost_usd`/`model`/`judge_usage` parse từ run-details footer; **bidirectional flaky detection** (PASS→FAIL và FAIL→PASS vs run trước) → `flaky`/`prior_verdict`/`flaky_count`.
  - `--check-baseline` / `--update-baseline` gate.
- **`evals/compare.py`** (mới, stdlib-only) — merge nhiều run JSON → bảng so sánh model: pass rate, recall, judge, tokens, duration, cost, flaky.
- **`evals/case_runner.py` + `harness_eval.js` + `evals/specs/`** — structural spec engine (config invariants + wiring).
- **`evals/alert.py`** — tạo GitHub issue khi vi phạm ngưỡng (token chain: App JWT → PAT → .secrets.toml → gh CLI).
- **`evals/judge.py`** — LLM judge + anti-ceiling guard.
- **51 test files pytest** — suite hiện **~972 tests pass** [measured, local + VPS]. Coverage: run store, outcome, confidence thresholds, parity features (BugBot/Qodo/CodeRabbit), GitHub app integration (coalesced dispatch, concurrency, autocommand failure), delta review, dashboard (auth, i18n parity, llm), eval compare, generate tests, reaction learnings, verified fields, repo config/knowledge/learnings, shed order, wiki...
- **CI**: `ci.yml` (ruff E9/F + pytest), `deploy.yml` (self-hosted → `deploy/deploy.sh`), `eval.yml` (nightly + hard corpus signal-only).

---

## 4. Trạng thái dự án

Triết lý **proof-gated** giữ nguyên: feature mới phải qua A/B eval; nhiều hướng đã REFUTED (multi-pass ensemble, dimension-specialized, reasoning JSON).

### Đã hoàn thành gần đây

- **AtoZ rounds v1** (`feat/atoz-rounds`, merged `27acad4`): dashboard overhaul (wiki reader, codebase scan, analytics charts, SSE), repo-context verification (repo_knowledge + existence_check + verifier_repo_context), learnings loop (human replies → `TEAM FEEDBACK` block), PR commands batch (/pause /rate /repo-config /resolve /review full|deep|fast), token-budget shedding, coalesced retriggers.
- **AtoZ rounds v2** (`feat/atoz-rounds-v2`, merged `848fe1e`): verified finding fields (`reproduction`/`fix_prompt`/`category`), `/tests`, `/ask` repo-grounded, reaction learnings (👍/👎 → suppression signal), `customRules`/`exclusions`, comment routing + resolved section + context footer, acceptance analytics (trend/category/reactions), latency p50/p90/p95 + cost-per-PR, eval tiers/flaky/compare, UX fixes (contrast, shimmer, toast, retry, breadcrumb).
- **Dashboard auth** (`efcc70f` + `d7e5d13` + `047ec6c`): cookie-session thay Basic popup; shared htpasswd store với Cliproxy qua nginx `auth_request` → `/auth/check`; apr1-MD5 pure-Python.
- **Deploy**: VPS `134.185.82.60` chạy `main` branch, systemd `ai-review`, nginx proxy `/ai-review/`→:3000, `/cliproxy/`→:8317 (CPA), `/v1/` public inference, `/v0/management/` CPA self-auth.

### Backlog / giới hạn đã biết

- Time-to-first-review metric: thiếu PR-opened timestamps trong run records.
- `evals/runner.py --help` crash trên console cp1252 Windows (diacritics có sẵn; Linux OK).
- `crypt` module deprecated — Python 3.13 sẽ xóa; apr1 đã pure-Python nhưng bcrypt/sha-crypt fallback cần thay thế khi nâng cấp.
- Backlog cũ còn: TREX runtime validation, symbolic fix verification, recursive summarization, risk-tier routing, ticket-aware validation (Jira AC), benchmark-as-reward, AACR-Bench, AST slicing, deterministic rules hybrid, mixture-of-prompts, multi-role review.

---

## 5. Vấn đề & điểm yếu

### 5.1 Độ phức tạp tích lũy

| Mức | Vấn đề | Bằng chứng |
|---|---|---|
| Cao | `litellm_ai_handler.py` (~3,700 dòng) + `cloud_auth.py` (~1,900 dòng) monolith; `pr_reviewer.py` giờ ~4,400 dòng | `[measured]` wc -l |
| Cao | `dashboard.py` ~2,900 dòng — reads/writes/scan/wiki/llm/settings chung 1 file | `[measured]` |
| Cao | ~1,100 lint violations tồn tại sẵn; CI chỉ ruff E9/F | `[measured]` ci.yml |
| Cao | Config surface lớn + 3 lớp override (global / `.shino-review.json` / dashboard overrides) | `[inferred]` |
| Trung | Feature flags `SHINO_*` rải rác | `[inferred]` |
| Trung | Dual Rust/Python mọi hàm native | `[inferred]` |
| Trung | `web/app.js` monolith đã tách → 21 module/11 areas — tốt hơn nhưng mỗi area vẫn single-file lớn (reviews.js, stats.js...) | `[measured]` find web/ |
| Thấp | Magic numbers rải rác (fuzzy 0.63, line tol 40...) | `[inferred]` |

### 5.2 Feature flags / dead code

- `static_triage_enabled=false`, `business_logic_pass_enabled=false` (PROVEN non-viable free tier), `model_routing` (chưa chứng minh benefit), `delta_review_enabled=false`, `auto_approve_enabled=false`, `review_status_check_enabled=false`, `ac_traceability_enabled=false`, `fix_commit_enabled=false`, `outdated_rate_footer_enabled=false` — implemented nhưng tắt.
- Dead code: `openai_ai_handler`/`langchain_ai_handler` (cold path), `help_docs` disabled, deprecated `commitable_code_suggestions` spelling; `servers/review_upgrade.py` cần verify còn được gọi.
- Dashboard auth: password-only mode vẫn tồn tại song song htpasswd — cần document rõ precedence (đã có trong README).

### 5.3 Deploy & vận hành

- **Không rollback**: `deploy/deploy.sh` chỉ `git pull` main.
- **Không HA**: single systemd process, `Restart=always`.
- **Drain timeout** `DRAIN_TIMEOUT=600s` có thể thiếu cho review LLM dài.
- **Health check phụ thuộc dashboard** — `/api/dashboard/overview` chậm → deploy báo fail dù service khỏe.
- **Boot chậm ~90s** sau restart (import nặng) — trong khoảng đó nginx trả 502/500; client retry cần thiết.
- **`bin/ai-review-gateway`** compiled binary, không docs.
- **Session secret phụ thuộc file htpasswd**: sửa file → invalidate mọi session (by design, nhưng cần biết khi rotate).
- htpasswd file `root:www-data 640` — app user cần group www-data; quên bước này = login luôn fail.

### 5.4 Marketplace readiness — NOT READY

- P0: privacy policy URL, per-installation data isolation, support contact, listing assets.
- Single-tenant: `/retrigger` có token nhưng shared `repo_memory/`; installation_id handling chưa đúng; shared htpasswd auth là single-tenant assumption.
- LLM data-sharing disclosure bắt buộc.

### 5.5 Eval gaps

- Hard corpus recall 0.75 — signal-only, không gate → regression có thể bị che.
- `REPOCTX-01` timeout 480s → không thực sự được eval.
- Chưa có eval cases cho: business_logic pass, repo learnings, static triage, model routing, reaction learnings, addressed detection, comment routing.
- Eval mới (tiers/flaky/compare) đã có infra nhưng corpus `smoke`/`hard` tier coverage cần audit.

### 5.6 Security observations

Điểm mạnh giữ nguyên: HMAC webhook, body limit, SSRF guard, secret redaction đa lớp, `custom_merge_loader` chặn includes, `repo_memory` fail-closed, `secrets.compare_digest`, CLI argv-list, Jira URL validation.

Mới:
- **Auth surface giờ có 3 lớp**: nginx `auth_basic` (cliproxy cũ → đã thay `auth_request`), app cookie session (dashboard), CPA management key (`/v0/management/`). `/v1/` inference public by design (API key trong Authorization).
- apr1-MD5 là hash yếu (MD5-based) — chấp nhận được vì đây là credential store chia sẻ với nginx Basic auth vốn cũng chỉ hỗ trợ apr1; nếu threat model cao hơn cần migrate sang bcrypt (`htpasswd -B`) — code đã fallback `crypt` cho `$2*`.
- Login endpoint không rate-limit — brute-force apr1 (1000 rounds MD5) khả thi; nên thêm throttle nếu expose public.
- Cookie `secure` flag chỉ set khi request thấy HTTPS — VPS hiện HTTP port 80 → cookie không Secure (chấp nhận được nội bộ, cần biết nếu sau này gắn TLS).
- Gerrit SSH password trong URL (dựa vào redaction); circuit state không integrity check; regex redaction chỉ cover known patterns.

---

## 6. Nhận định tổng thể

`[inferred]` Fork tiếp tục trưởng thành: hai chương trình AtoZ đưa Graphite/Cubic/CodeRabbit parity về cả review quality (verified fields, categories, fix prompts, addressed detection), analytics (acceptance, cost/PR, latency percentiles), eval maturity (tiers, flaky, model compare), lẫn UX (wiki reader, scan, palette, i18n). Auth model đã thống nhất: một credential store + một login page cho mọi service sau nginx.

Rủi ro chính:

1. **Độ phức tạp tích lũy** — `pr_reviewer.py` ~4.4k dòng, `dashboard.py` ~2.9k dòng, config 3 lớp; refactor chia module là hướng đi tự nhiên tiếp theo.
2. **Deploy/ops đơn giản** — single process, boot 90s, không rollback, không HA.
3. **Free-tier ceiling** — recall hard corpus 0.75, nhiều feature PROVEN bị tắt vì timeout.
4. **Auth mới cần hardening dần** — rate-limit login, TLS + Secure cookie, bcrypt migration nếu cần.

---

## Phụ lục: cấu trúc thư mục chính

```
pr_agent/          # core package
  agent/           # PRAgent dispatch + request_policy
  tools/           # 18 tools (reviewer, description, questions, tests, labels...)
  algo/            # ~55 modules: pipeline, verify, dedup, state, routing, learnings
  algo/ai_handlers/# litellm/openai/langchain + cloud_auth
  git_providers/   # 10 providers
  servers/         # webhooks, github_app, dashboard, dashboard_auth, ops_panel...
  mosaico/         # A2A server
  telemetry/       # OTel + Prometheus
  settings/        # configuration.toml + .secrets.toml (symlink)
evals/             # runner, judge, compare, specs, corpus (tiers), history, runs
tests/             # 51 pytest files (~972 tests)
web/               # dashboard SPA — feature/<area>/ modules + login.html
repo_memory/       # runtime state: review_runs, learnings, wiki, overrides (gitignored)
deploy/            # systemd unit, nginx conf, deploy.sh
docs/              # architecture, marketplace, plans (active/completed), hosting
research/          # competitor research + candidates
skills/            # shino-review, architecture-standards, security-hardening
native_rust/       # Rust accel → libshino_native.so
```
