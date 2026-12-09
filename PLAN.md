# PLAN.md — AI-Review Upgrade Plan (proof-gated)

Branch: `main` (toàn bộ proof branches + AtoZ overhaul rounds 1-7 đã merge, HEAD `a9699af`)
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
- ~~Repo graph / codebase semantic index~~ → **P3 DONE**: repo_knowledge + existence_check + route/callee/verifier context (xem P3). Còn lại: full graph/embeddings cho semantic service bugs.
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
- Logic-gap detection: PR promises vs code (Codacy); missing-test-for-critical-function. → **P4.1 business_logic pass implemented, opt-in off** (free-tier timeout).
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

### P3.1 — Repo knowledge index (moat, ưu tiên cao nhất) — ✅ DONE
- `.gitnexus` index đã tồn tại trên library-management (14,224 symbols, 34,600 relationships, 619 flows) — **tận dụng ngay**, không cần xây mới. `shino_context_enricher` query GitNexus `context`/`query`/`impact` cho các file trong diff → inject symbols/routes/schema liên quan vào prompt trước review.
- Fallback cho repo không có index: tree-sitter symbol index đơn giản (files/classes/functions) + ripgrep-based identifier existence check.
- Deliverable: `algo/repo_context.py` — input diff filenames → output context block (definitions, call sites, schema/routes hints) append vào `extra_instructions` hoặc patch context.
- **Kết quả**: `algo/repo_knowledge.py` (101137e, merged f0bc102) — extract refs từ diff → MISSING/RESOLVED report → inject `repo_context` prompt var. `.gitnexus` không có trên test repos → filesystem/provider-API fallback + shared clone cache (1dac9c2). PR-added files được skip đúng (54ef888).

### P3.2 — Deterministic existence verification (precision, không cần LLM) — ✅ DONE
- Pre-review check (engine-side, trước khi gọi LLM): với mỗi identifier mới xuất hiện trong diff (class names, `Model::`, column names, route paths), verify tồn tại trong repo index → inject cảnh báo "identifier X không tìm thấy trong repo" vào prompt hoặc tự tạo finding P1.
- Post-review check: mỗi finding claim "X is undefined/missing/not registered" → verify ngược lại repo index trước khi publish (chặn cả hallucination lẫn miss).
- Đây là lớp Cubic thắng nhờ repo scan — implement được deterministic, rẻ, không tốn token.
- **Kết quả**: `algo/existence_check.py` (22bcc39, merged 9989b0c) — PHP/JS/TS imports, `new X`, `X::`, routes, SQL tables → inject [P1] findings + `verify_finding_claims` post-review; P3.6 mở rộng: column/property vs model fillable, array-return finder shape, route registration (a388f4f/cfec628/7417c0f, 15 pytest pass).

### P3.3 — Wire crossfile context vào webhook path — ✅ DONE
- `SHINO_CROSSFILE_CONTEXT` hiện opt-in qua env — chuyển sang per-repo settings (`.pr_agent.toml` hoặc repo_memory config) để bật riêng repo có index tốt.
- Verify `SHINO_CROSSFILE_REPO` resolution hoạt động trên webhook server (env vars có được set không — learnings agent từng phát hiện env unset → glob-all fallback; cần repo-slug wiring tương tự).
- **Kết quả**: `crossfile_context_enabled` + `crossfile_context_repos` settings (merged f0bc102). Caveat: cần local checkout → inert trên pure-API webhook.

### P3.4 — Corpus case mới — ✅ DONE
- Thêm case vào `evals/corpus/review_cases_hard.json`: PR tham chiếu model/file/column không tồn tại + thiếu route (mô phỏng PR#270) → đo recall trước/sau P3.1+P3.2.
- **Kết quả**: case REPOCTX-01 + fixture `evals/corpus/fixtures/repocontext-01.diff`.

### P3.5 — Verify trên prod — ✅ PROVEN (4/4 Cubic classes)
- Enable P3.1+P3.2 cho `hayato-shino05/library-management` (có sẵn .gitnexus) → retrigger PR#270-style diff → so findings với Cubic baseline (4 repo-context bugs).
- **Kết quả** (run 20:50): bắt được cả 4 — [P1] missing Reservation.php, [P1] column mismatch `available_copies`, [P1] array/object confusion `Book::find`, [P2] missing route registration. 10 findings, injected dedup sạch, không FP mới.

### P3.6+ — Mở rộng repo-context stack — ✅ DONE
- **P3.7 callee-context injection** (37d5d3c): `CALLEE CONTEXT:` section — resolve `X::y()`/`new X()`/module.func từ added lines → signature + body excerpt (cap 6 callees/4k chars).
- **P3.8 repo index + clone persistence** (37d5d3c): `_RepoIndex` disk cache per repo+sha (TTL 6h) + clone reuse; smoke 0.31s→0.03s.
- **P3.9 API ROUTE CONTEXT** (11c74bb): resolve frontend HTTP calls → backend handler/service chain; P3.13 callee depth-2 + P3.14 (d98f90a); route reads memoized + ROUTE_MAX_READS raised (11beeca) — live: `/holds/{id}/fulfill` → `HoldController::fulfill` → `HoldService::fulfillHold` full chain.
- **P3.12 reasoning+confidence schema** (c304579): mỗi finding bắt buộc `**Why:**` reasoning + confidence; surface trong comments.
- **P3.15 verifier repo-evidence** (e62d4c6 + e91fb75): verifier nhận repo-evidence context collector + repo-aware prompts — live findings cite repo evidence verbatim.
- **P3.16 repo context files ingestion** (086fea8): ingest repo context files vào REPO KNOWLEDGE.

**Success criteria**: bắt được ≥3/4 repo-context bug classes của Cubic trên test PR, FP không tăng trên FP-XSS-01 adversarial case. → **ĐẠT: 4/4 trên PR#270 prod run; benchmark round 2-3 trong `research/benchmark-p3-final.md`.**

---

## P4 — Close the intent/business-flow gap (branch `feat/p4-intent-gap`, Draft PR#16)

Follow-up sau P3 — nhắm vào lớp cuối Cubic dẫn: functional UX/business-flow bugs cần workflow-intent reasoning (pagination mất selection, per-item vs batch semantics, state loss, existence-only frontend gates).

### P4.1 — Business-logic second pass — ✅ IMPLEMENTED, disabled (non-viable free tier)
- `algo/business_logic_review.py` (f2bfecf): opt-in second review pass săn UI/API contract mismatch, batch-vs-per-item semantics, state loss across pagination/refetch, existence-only frontend gates, stuck-UI error paths. Merge vào key_issues_to_review trước verifier; dedup vs primary findings.
- Config `business_logic_pass_enabled=false` — **live evidence**: free-tier models TimeoutError → fail-open; round-3 benchmark (#271/#273) chạy main-pass only. **Round-4 verdict (90870fd): non-viable trên free tier** — ~15k-token call timeout 300s kể cả sau chunk + diet prompt (73b0086). Chỉ revisit khi có paid/faster `business_logic_pass_model` → xem P2-1 trong `research/atoz-feature-backlog.md`.

### P4.2 — Repo learnings loop — ✅ IMPLEMENTED, enabled (acceptance-rate chưa đo)
- `algo/repo_learnings.py` (ce14439, merged fa4d545): capture human replies tới findings của mình (pull_request_review_comment + issue_comment webhooks) → store per-repo JSONL với sentiment heuristic → inject `TEAM FEEDBACK` section vào review prompt.
- `learnings_enabled=true` (bật ở ec2c37e) — capture + inject TEAM FEEDBACK đang live; còn đo acceptance-rate trên prod data tích lũy.

### P5 — Review scheduler hardening — ✅ DONE, verified live
- **Coalescing scheduler** (92819e4): concurrent review triggers per PR fold thành 1 pending rerun thay vì N duplicate queued reviews — log "Retrigger coalesced into pending rerun".
- Queued-ack + retrigger failure notice trong github_app server.

### Token-budget repo-context shedding — ✅ DONE, verified live
- `fix(pr_reviewer)` (9cf6351): khi prompt vượt `max_model_tokens` clamp, shed repo-context sections progressive (gitnexus → API route → callee → excerpts → project context → deterministic checks cuối) rồi refit. Fired 5× trên PR#271 — review hoàn thành thay vì chết "packed review diff does not fit the token limit".

**Benchmark**: round 3 (2026-12-04) trong `research/benchmark-p3-final.md` — full stack live trên 6 test PRs. Deterministic classes parity; semantic frontend/business-flow vẫn là gap còn lại (Cubic dẫn) → P4.1 là lever tiếp theo khi có model đủ nhanh.

---

## P6 — AtoZ product/ops overhaul (research/atoz-feature-backlog.md + atoz-ux-backlog.md)

7 rounds trên `main` (73299a2 → a9699af, 2026-12-04). Dashboard rebuild thành Operate-mode SPA — tabs Now / Reviews (PR inbox) / Eval / Benchmark / Stream / Settings, VI/EN i18n, JSON API dưới `/api/dashboard/`.

### Infra P0 — ✅ DONE
- **Run store** `algo/review_run_store.py` (73299a2): `repo_memory/review_runs.jsonl` (cap 2000 lines, atomic append) + `repo_memory/failure_alerts.json` — nền dữ liệu cho inbox/analytics/findings, fail-open.
- **Log rotation** (73299a2): copytruncate-style guard trong `pr_agent/log/__init__.py` — `pr-agent.log` từng 125MB unbounded.
- **Eval regression gate** (971cd30): `eval.yml` nightly cron `17 2 * * *` + `workflow_dispatch`; `runner.py --check-baseline` so `evals/baseline.json` với per-metric tolerances.
- **Repeated-failure alerts** (73299a2): streak ≥3 failures per repo#PR → 1 throttled notice (6h interval); counters trên dashboard overview.

### Product P0/P1 — ✅ DONE (phần lớn sau flag, default off trừ ghi chú)
- **Delta/incremental review** `delta_review_enabled=false` (971cd30): watermark `repo_memory/delta_state.json` per repo#PR → scope diff theo files changed since last reviewed sha; fail-open full review khi thiếu state/compare lỗi.
- **Thread resolution** `resolve_fixed_review_threads=true`: finding RESOLVED → GraphQL `resolveReviewThread` batch (`github_provider.py:1463`), best-effort, cap 20/run.
- **Repo instructions** `repo_instructions_enabled=true` (73299a2): `.shino-review.md` / `.github/shino-review.md` / `AGENTS.md` / `CLAUDE.md` từ PR base ref → inject `REPO INSTRUCTIONS` (untrusted, ~8KB cap).
- **Settings write-path** (971cd30): `POST /api/dashboard/settings` whitelist non-secret keys → `repo_memory/dashboard_overrides.toml` last-precedence layer; `.secrets.toml` không bị ghi.
- **PR inbox + findings detail + analytics**: `/api/dashboard/runs` (bounded findings payload: severity/verifier verdict), `/api/dashboard/analytics` rollups (reviews/day, findings by severity/repo, failure rate), inbox UI với severity donut + vim-nav shortcuts.
- **Eval run button** (73299a2): `POST /api/dashboard/eval/run` — background subprocess, concurrent-run guard.
- **Auto-approve** `auto_approve_enabled=false` (a9699af): gates = publish ok, zero P0/P1, mọi finding verifier-confirmed ≤ `auto_approve_max_severity` (P3), không draft, repo allowlist, rate-limit 1/repo/giờ (`repo_memory/auto_approve_state.json`).
- **Commit status** `review_status_check_enabled=false` (585440c): post commit status `ai-review/shino` lên head SHA.
- **Outdated-rate** (585440c): `OUTDATED_RATE` log metric luôn emit; footer flag `outdated_rate_footer_enabled=false`.
- **Fix-commit fences** `fix_commit_enabled=false` (a9699af): giữ `suggestion` code fences trong inline comments → GitHub native "Commit suggestion" button; không fabricate fixes.
- **Eval corpus 15→24** (a9699af): thêm JS/Go/TS/Py bug classes + clean traps; judge evidence-cap (overall ≥4.5 không có concrete diff evidence → cap 4.0). `baseline.json` re-seed — file note yêu cầu `--update-baseline` sau real-pipeline run tiếp theo.

### Next-up (backlog P1/P2 remainders)
- **P1-6 severity calibration — UNBLOCKED**: corpus 24 cases + `algo/severity.py` P0-P3 live + verifier kept-set sẵn → sweep per-category confidence/severity thresholds (Todo T6 còn mở; `num_max_findings=3` thực tế — README vẫn ghi 6, cần sync).
- **Nightly-eval → hard-corpus decision — PENDING baseline regen**: gate hiện chạy `--dry-run` specs; `baseline.json` note yêu cầu regen (`--update-baseline`) sau reviewed real-pipeline run rồi mới quyết định gate trên hard corpus 24-case.
- **Learnings acceptance-rate**: `learnings_enabled=true` đang live — đo accept/reject trên prod trước khi coi loop proven (T9).
- **P2 (deps model-tier/infra)**: P2-1 business pass re-enable (cần paid/faster model); P2-2 agentic pull-context verifier (bounded file-read turn); P2-5 marketplace listing; P2-6 global concurrency cap; P2-7 restart-resume run store; P2-10 ticket-aware validation. **Deferred/infeasible**: P2-3 TREX (XL, infra), P2-4 multi-role (chờ A/B infra + model nhanh), P2-8 pre-PR tier (no local-CLI surface), P2-9 cross-repo retrieval (repo count thấp).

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

---

## Token & Performance Optimization (feat/token-perf-opt, 2026-12-09)

Branch: `feat/token-perf-opt` — multi-agent program (6 research + 6 implementation agents), mọi item có unit-test proof; eval smoke trên VPS đang chạy.

### P0 — token/latency waste đã chứng minh trong code

| Item | Thay đổi | Proof |
|---|---|---|
| P0.1 `repo_context` 1 lần/chunked review | `_CHUNK_REPO_CONTEXT_ONCE` (setting `pr_reviewer.chunk_repo_context_once`); blank per-call, không mutate `self.vars`; failed chunk tự re-send | `tests/chunk_repo_context_once_test.py` 7 tests |
| P0.2 verifier per-batch diff scoping | `_scope_diff_for_findings` — chỉ hunks của files chứa findings/batch; full-diff fallback khi thiếu file info / ≥90% size / parse fail | `tests/finding_verifier_diff_scope_test.py` 10 tests |
| P0.3 parallel context attaches | `_attach_review_contexts` — `asyncio.gather` + `to_thread`; lock chỉ quanh merge `repo_context` (race 6/7 methods cùng RMW đã fix); fail-order semantics giữ nguyên | concurrency + race tests trong chunk_repo_context_once_test |
| P0.4 clean-case judge bypass | `_case_expects_zero_findings` + `_review_findings_count`; clean + 0 findings → PASS `judge:"skipped_clean"`; unparseable → không bypass | eval_runner_test +18 tests |

### P1 — caches mới

- `repo_knowledge.py`: PROJECT CONTEXT cache `_project_context_cache` (64 entries, 1h TTL, fingerprint = mtime+size của context dirs/files; API backend key theo context_ref). Diff-relevant sections KHÔNG cache.
- `repo_context.py`: `_repo_file_content_process_cache` (512 entries, 5min TTL) keyed (provider_class, pr_url, path, ref, from_default_branch). Sibling fetches cố ý không cache (per-requester authorization).
- `github_provider.py`: process-level caches — issue comments + review comments (60s), `.pr_agent.toml` settings (300s + snapshot restore), file contents (300s, sha-pinned preferred, 404 negative cached), languages (300s). Mọi publish/edit/delete path invalidate comment caches.
- `dashboard.py`: analytics key = (path, size, mtime_ns, compact, date) + 30s TTL backstop.

### P2 — dashboard/web

- API: `?findings=summary` (/runs), `?compact=true` (/analytics), `?patches=summary` (/pr) — backward compatible, defaults unchanged.
- Frontend: inbox/overview/verdicts dùng summary mode; stats fetch compact mỗi poll + full chỉ khi signature đổi; `pollEvery` backoff ×2→×4 cap khi payload giống hệt; `defer` 22 scripts; **system font stack** (bỏ Google Fonts — fix overused-font audit + bỏ render-blocking request); side-tab accents → glyph/frame; login text ≥12px.
- `docs/hosting.md`: nginx gzip + Cache-Control snippet cho static assets.

### P3 — evals

- Judge verdict cache `evals/.judge_cache.json` — SHA256(gt+output+models+prompt), 500 entries LRU, atomic write, failures không cache.
- Smart retry: transient-only (timeout/conn/429/5xx) qua `__cause__` chain; parse/schema errors fail-fast 1 attempt.
- P3.3 index-cache reuse: **N/A verified** — eval cases là synthetic diffs, không có repo HEAD chung → không có cache key an toàn.

### Trạng thái

- Local: **1052 tests passed** (+80 so với 972 baseline).
- Eval smoke `--tier smoke` trên VPS worktree (settings_prod/cliproxy:8317): **4/4 PASS — recall 1.0, FP=0, judge avg 5.0, ~45k tokens** [measured eval-20261209-113847]. CLEAN-CODE-01 dùng `skipped_clean` bypass (judge tiết kiệm 1 call). Lưu ý infra: judge chỉ đọc root `.secrets.toml` `[openai]` — trên VPS phải trỏ 8317 thay vì 20128 (pre-existing gap, không liên quan changes).
- Design audit: fonts/side-tab/undersized-text findings đã fix; còn ~90 chỗ microtext 9.5–11.9px trong console là dense ops aesthetic cố ý — chưa đụng tới.

---

## Phase 3 — Research round 2 (5-agent sweep, post token-perf merge)

Scope: everything NOT already shipped in Phase 2 (chunk dedup, verifier diff scoping,
parallel attaches, eval judge bypass/cache/retry, repo+file caches, GH API caches,
dashboard trims/poll backoff/defer, eval --workers, lazy patches, alert dedup+infra guard,
judge secrets chain, systemd nightly eval timer).

### A — Safe now (no eval needed)

- **A1 `model_weak` for weak stages** — `/describe`, `/ask`, `/line_questions`,
  `/update_changelog`, finding verifier all run primary model. Set
  `model_weak = openai/openrouter/nvidia/nemotron-3.5-lightning:free`
  (already fallback #4 → proven). Evidence: `configuration.toml:11`, `algo/utils.py:75-80`,
  `.secrets.toml:15`. Risk: low (classification/formatting tasks).
- **A2 `model_routing` small-PR rule** — built but `enable=false` (`configuration.toml:872`,
  `algo/model_routing.py`). Rule: `max_hunks<=5, max_files<=3 -> lightning`. Large PRs unchanged.
- **A3 Trim fallback chain 7->4** — tail gemma/ernie almost never reached; circuit breaker
  covers transient. `.secrets.toml:5-12`.
- **A4 Async file I/O hot path** — `review_run_store._append_run_line` (L410) +
  `output_sinks.FileSink` (L58) block event loop per review.
- **A5 Parallel repo-context file fetches** — `_iter_repo_context_files`
  (`repo_context.py:416-512`) fetches sequentially; 10 files = 10 serial API calls.

### B — Needs eval A/B (no quality regression allowed)

- **B1 Tiny-PR fast path** — no `is_small_pr` gate exists; verifier + repo_context run even
  for <5-hunk diffs (`pr_reviewer.py:3787`). A/B: gate vs baseline on `--tier smoke`.
- **B2 Shorten reviewer Field() descriptions** — ~40 verbose descriptions
  (`pr_reviewer_prompts.toml:70-104`), est. 1-1.5k tok/prompt.
- **B3 `repo_context_max_lines` 500->300 + `skills.max_skills_tokens` 8000->4000**
  (`configuration.toml:47,927`).
- **B4 `include_line_numbers` per-tool opt-out** — +~15% diff size in non-review tools
  (`pr_reviewer.py:1027`).
- **B5 `enable_pr_diagram=false`, auto `/describe` off** (`configuration.toml:446,450`).

### C — Instrumentation (measure before optimizing)

- **C1 judge_usage blind spot** — 67+ history files all `judge_usage:null`; gateway does
  not return usage (`evals/judge.py:228`). Fix gateway or parse alternative.
- **C2 Per-stage token breakdown** — run store only has totals; tag each LLM call with
  stage to see verifier/ensemble/weak shares. Measured baseline: ~16-21k prompt tok/case
  (eval-20261207-030438).
- **C3 `evals/compare.py` token-delta column** — exists partially; formalize % diff vs
  baseline run as the A/B proof instrument for all B items.

### Ops fixes landed during research

- Cliproxy management IP-ban (brute-force lockout, in-memory) cleared via
  `systemctl restart cliproxyapi`; management endpoints healthy (401 key-required, not 403).
- Permanent fix: `trusted-proxies: [127.0.0.1]` in `/opt/CLIProxyAPI/config.yaml` — CPA
  now honors nginx `X-Forwarded-For`, so bans key on the real client IP instead of the
  shared `127.0.0.1` bucket (one user's failed key attempts no longer lock out everyone).
- `ai-review-eval.timer` live: daily 03:00 UTC `runner.py --check-baseline`.
